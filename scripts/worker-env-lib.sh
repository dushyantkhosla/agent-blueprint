# shellcheck shell=bash
# Shared effective-value lookup for worker token preflight and dev startup.
# Matches Docker Compose .env parsing/interpolation: shell environment values
# take precedence over the root .env; otherwise the last assignment in the
# file is parsed with Compose quoting, escapes, comments, multiline values and
# ${VAR}/$VAR interpolation. Unsupported or malformed syntax (including text
# after a quoted value) fails closed. Values are never printed.
# Host requirement: python3 (or python) is used for the parser; if neither is
# available, env lookup and dev startup fail closed with a clear error.

_worker_env_python() {
  local python_bin
  if command -v python3 >/dev/null 2>&1; then
    python_bin=python3
  elif command -v python >/dev/null 2>&1; then
    python_bin=python
  else
    echo "worker-env: python3 is required to parse .env with Compose semantics" >&2
    return 2
  fi
  "$python_bin" -I - "$@" <<'PY'
import os
import re
import sys

VAR_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class DotenvError(Exception):
    pass


def _is_name_start(char):
    return char == "_" or "A" <= char <= "Z" or "a" <= char <= "z"


def _is_name_char(char):
    return _is_name_start(char) or "0" <= char <= "9"


def _expand(text, lookup):
    output = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "$":
            value, index = _parse_dollar(text, index, lookup)
            output.append(value)
        else:
            output.append(char)
            index += 1
    return "".join(output)


def _parse_dollar(text, index, lookup):
    length = len(text)
    if index + 1 >= length:
        return "$", index + 1
    nxt = text[index + 1]
    if nxt == "$":
        return "$", index + 2
    if nxt == "{":
        depth = 1
        cursor = index + 2
        while cursor < length:
            if text[cursor] == "$" and cursor + 1 < length and text[cursor + 1] == "{":
                depth += 1
                cursor += 2
                continue
            if text[cursor] == "}":
                depth -= 1
                if depth == 0:
                    break
            cursor += 1
        if cursor >= length:
            raise DotenvError("invalid variable interpolation")
        expression = text[index + 2 : cursor]
        return _eval_expression(expression, lookup), cursor + 1
    if _is_name_start(nxt):
        cursor = index + 1
        while cursor < length and _is_name_char(text[cursor]):
            cursor += 1
        name = text[index + 1 : cursor]
        value, present = lookup(name)
        return (value if present else ""), cursor
    return "$", index + 1


def _eval_expression(expression, lookup):
    match = VAR_RE.match(expression)
    if not match:
        raise DotenvError("invalid variable interpolation")
    name = match.group(0)
    rest = expression[match.end() :]
    value, present = lookup(name)
    if not rest:
        return value if present else ""
    for operator in (":-", "-", ":?", "?", ":+", "+"):
        if rest.startswith(operator):
            argument = rest[len(operator) :]
            if operator == ":-":
                if present and value != "":
                    return value
                return _expand(argument, lookup)
            if operator == "-":
                if present:
                    return value
                return _expand(argument, lookup)
            if operator == ":?":
                if not present or value == "":
                    raise DotenvError(f"required variable {name} is missing a value")
                return value
            if operator == "?":
                if not present:
                    raise DotenvError(f"required variable {name} is missing a value")
                return value
            if operator == ":+":
                if present and value != "":
                    return _expand(argument, lookup)
                return ""
            if operator == "+":
                if present:
                    return _expand(argument, lookup)
                return ""
    raise DotenvError("unsupported variable interpolation")


def _strip_unquoted_comment(raw):
    depth = 0
    index = 0
    while index < len(raw):
        if raw[index] == "$" and index + 1 < len(raw) and raw[index + 1] == "{":
            depth += 1
            index += 2
            continue
        if raw[index] == "}" and depth > 0:
            depth -= 1
            index += 1
            continue
        if raw[index] == "#" and depth == 0 and index > 0 and raw[index - 1] == " ":
            return raw[:index].rstrip(" \t")
        index += 1
    return raw.rstrip(" \t")


def _parse_double_quoted(raw, lines, line_index, lookup, start_line):
    output = []
    index = 1
    while True:
        if index >= len(raw):
            line_index += 1
            if line_index >= len(lines):
                raise DotenvError(f"line {start_line}: unterminated quoted value")
            output.append("\n")
            raw = lines[line_index]
            index = 0
            continue
        char = raw[index]
        if char == '"':
            return "".join(output), line_index, raw[index + 1 :]
        if char == "\\":
            if index + 1 >= len(raw):
                output.append("\\")
                index += 1
                continue
            nxt = raw[index + 1]
            escapes = {
                "n": "\n",
                "r": "\r",
                "t": "\t",
                '"': '"',
                "\\": "\\",
                "$": "$",
                "a": "\a",
                "b": "\b",
                "f": "\f",
                "v": "\v",
            }
            if nxt in escapes:
                output.append(escapes[nxt])
            else:
                output.append("\\" + nxt)
            index += 2
            continue
        if char == "$":
            value, index = _parse_dollar(raw, index, lookup)
            output.append(value)
            continue
        output.append(char)
        index += 1


def _parse_single_quoted(raw, lines, line_index, start_line):
    output = []
    index = 1
    while True:
        if index >= len(raw):
            line_index += 1
            if line_index >= len(lines):
                raise DotenvError(f"line {start_line}: unterminated quoted value")
            output.append("\n")
            raw = lines[line_index]
            index = 0
            continue
        char = raw[index]
        if char == "'":
            return "".join(output), line_index, raw[index + 1 :]
        output.append(char)
        index += 1


def _validate_quoted_trailing(trailing, line_number):
    rest = trailing.lstrip(" \t")
    if rest and not rest.startswith("#"):
        raise DotenvError(
            f"line {line_number}: unsupported text after quoted value"
        )


def parse_dotenv(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise DotenvError("unable to read env file") from exc
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = [line.rstrip("\r") for line in text.split("\n")]
    values = {}
    lookup = lambda name: (
        (os.environ[name], True) if name in os.environ else (
            (values[name], True) if name in values else ("", False)
        )
    )
    index = 0
    while index < len(lines):
        line = lines[index]
        start_line = index + 1
        stripped = line.lstrip(" \t")
        index += 1
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export") and len(stripped) > 6 and stripped[6] in " \t":
            stripped = stripped[6:].lstrip(" \t")
        equals = stripped.find("=")
        if equals < 0:
            continue
        key = stripped[:equals].strip()
        if not KEY_RE.match(key):
            raise DotenvError(f"line {start_line}: invalid variable name")
        raw = stripped[equals + 1 :].lstrip(" \t")
        try:
            if raw.startswith("'"):
                value, consumed, trailing = _parse_single_quoted(
                    raw, lines, index - 1, start_line
                )
                _validate_quoted_trailing(trailing, start_line)
                index = consumed + 1
            elif raw.startswith('"'):
                value, consumed, trailing = _parse_double_quoted(
                    raw, lines, index - 1, lookup, start_line
                )
                _validate_quoted_trailing(trailing, start_line)
                index = consumed + 1
            else:
                unquoted = _strip_unquoted_comment(raw)
                value = _expand(unquoted, lookup)
        except DotenvError as exc:
            message = str(exc)
            if message.startswith("line "):
                raise
            raise DotenvError(f"line {start_line}: {message}") from exc
        if "\0" in value:
            raise DotenvError(f"line {start_line}: NUL is not allowed")
        values[key] = value
    return values


def effective_value(values, key):
    if key in os.environ:
        return os.environ[key]
    return values.get(key, "")


def main(argv):
    if len(argv) < 2:
        raise DotenvError("missing command")
    command = argv[1]
    try:
        if command == "value" and len(argv) == 4:
            values = parse_dotenv(argv[3])
            sys.stdout.write(effective_value(values, argv[2]))
            return 0
        if command == "same" and len(argv) == 5:
            values = parse_dotenv(argv[4])
            left = effective_value(values, argv[2])
            right = effective_value(values, argv[3])
            return 0 if left == right else 1
        if command == "empty" and len(argv) == 4:
            values = parse_dotenv(argv[3])
            return 0 if effective_value(values, argv[2]) == "" else 1
        if command == "export" and len(argv) == 3:
            values = parse_dotenv(argv[2])
            out = sys.stdout.buffer
            for key, value in values.items():
                out.write(key.encode("utf-8"))
                out.write(b"\0")
                out.write(value.encode("utf-8"))
                out.write(b"\0")
            out.flush()
            return 0
        raise DotenvError("unsupported command")
    except DotenvError as exc:
        print(f"worker-env: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
PY
}

env_value() {
  # env_value KEY [ENV_FILE] — effective value as seen by Compose.
  local key="${1:?env_value requires a key}" env_file="${2:-.env}"
  _worker_env_python value "$key" "$env_file"
}

env_values_equal() {
  # env_values_equal KEY1 KEY2 [ENV_FILE] — 0 equal, 1 different, 2 error.
  local key1="${1:?env_values_equal requires a key}" key2="${2:?env_values_equal requires a key}" env_file="${3:-.env}"
  _worker_env_python same "$key1" "$key2" "$env_file"
}

env_value_is_empty() {
  # env_value_is_empty KEY [ENV_FILE] — 0 empty, 1 non-empty, 2 error.
  local key="${1:?env_value_is_empty requires a key}" env_file="${2:-.env}"
  _worker_env_python empty "$key" "$env_file"
}

load_dotenv_compose() {
  # load_dotenv_compose [ENV_FILE] — export effective .env assignments that are
  # not already set in the shell environment (Compose precedence). Values are
  # passed via a private NUL-delimited temp file, never evaluated as shell.
  local env_file="${1:-.env}" tmp key value
  local shell_key_re='^[A-Za-z_][A-Za-z0-9_]*$'
  [ -f "$env_file" ] || return 0
  tmp="$(mktemp "${TMPDIR:-/tmp}/worker-env.XXXXXX")" || return 2
  if ! _worker_env_python export "$env_file" > "$tmp"; then
    rm -f "$tmp"
    return 2
  fi
  while IFS= read -r -d '' key && IFS= read -r -d '' value; do
    # Bash cannot export names like A-B/A.B/1KEY; leave those Compose-valid
    # entries for Compose itself to read from .env.
    if [[ ! "$key" =~ $shell_key_re ]]; then
      continue
    fi
    if [ "${!key+x}" != "x" ]; then
      export "$key=$value"
    fi
  done < "$tmp"
  rm -f "$tmp"
}
