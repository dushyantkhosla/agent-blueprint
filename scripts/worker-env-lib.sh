# shellcheck shell=bash
# Shared effective-value lookup for worker token preflight scripts.
# Follows Docker Compose interpolation precedence: a set environment variable
# overrides the root .env; otherwise the last active assignment in the file is
# parsed with basic dotenv quoting and inline-comment handling.

_trim_trailing_whitespace() {
  local value="$1"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s' "$value"
}

_parse_double_quoted() {
  local value="$1" output="" char next index=0
  while [ "$index" -lt "${#value}" ]; do
    char="${value:$index:1}"
    if [ "$char" = "\\" ] && [ $((index + 1)) -lt "${#value}" ]; then
      next="${value:$((index + 1)):1}"
      case "$next" in
        n) output+=$'\n' ;;
        r) output+=$'\r' ;;
        t) output+=$'\t' ;;
        '"' | "\\" | '$' | '#') output+="$next" ;;
        *) output+="\\$next" ;;
      esac
      index=$((index + 2))
      continue
    fi
    if [ "$char" = '"' ]; then
      break
    fi
    output+="$char"
    index=$((index + 1))
  done
  printf '%s' "$output"
}

parse_dotenv_value() {
  local raw="$1" first rest
  raw="${raw#"${raw%%[![:space:]]*}"}"
  first="${raw:0:1}"
  if [ "$first" = "'" ]; then
    rest="${raw:1}"
    if [[ "$rest" == *"'"* ]]; then
      printf '%s' "${rest%%\'*}"
    else
      printf '%s' "$rest"
    fi
    return 0
  fi
  if [ "$first" = '"' ]; then
    _parse_double_quoted "${raw:1}"
    return 0
  fi
  raw="${raw%%[[:space:]]#*}"
  _trim_trailing_whitespace "$raw"
}

env_value() {
  # env_value KEY [ENV_FILE] — effective value as seen by Compose interpolation.
  local key="$1" env_file="${2:-.env}" line stripped value="" found=0
  if [ "${!key+x}" = "x" ]; then
    printf '%s' "${!key}"
    return 0
  fi
  [ -f "$env_file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    stripped="${line#"${line%%[![:space:]]*}"}"
    case "$stripped" in
      "export ${key}="* | "${key}="*)
        value="${stripped#*=}"
        found=1
        ;;
    esac
  done < "$env_file"
  if [ "$found" = 1 ]; then
    parse_dotenv_value "$value"
  fi
}
