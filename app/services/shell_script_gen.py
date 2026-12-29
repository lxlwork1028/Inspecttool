"""Generate zero-dependency pure Shell (POSIX sh + curl) and PowerShell (curl.exe) inspection scripts."""

from __future__ import annotations

import json
import re
from typing import Any


def _safe_slug(text: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "")).strip("._-")
    return cleaned[:48] or fallback


def _sh_sq(val: Any) -> str:
    """POSIX single-quoted string literal."""
    return "'" + str(val if val is not None else "").replace("'", "'\"'\"'") + "'"


def _curl_cfg_esc(val: Any) -> str:
    """Escape a string for double-quoted curl --config (-K -) values."""
    s = str(val if val is not None else "").replace("\r", "").replace("\n", "")
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _json_str_esc(val: Any) -> str:
    s = str(val if val is not None else "")
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")


def _ps_sq(val: Any) -> str:
    """PowerShell single-quoted string literal (no variable expansion!)."""
    return "'" + str(val if val is not None else "").replace("'", "''") + "'"


def _resolve_protocol_host(dev: dict[str, Any], proto: str) -> str:
    if proto in {"redfish", "ipmi"}:
        return str(dev.get("ip") or "").strip()
    return str(dev.get("ssh_ip") or dev.get("ip") or "").strip()


def _safe_customer_slug(name: str) -> str:
    cleaned = "".join(ch if ch not in '<>:"/\\|?*\x00-\x1f' else "_" for ch in (name or "customer").strip())
    return cleaned[:50].strip(". ") or "customer"


def generate_linux_curl_sh(
    customer_name: str,
    slim_devices: list[dict[str, Any]],
    tool_map: dict[str, dict[str, Any]],
    timeout: int = 25,
) -> bytes:
    """Generate a POSIX sh + curl inspection script (zero Python, zero jq required)."""
    safe_cust = _safe_customer_slug(customer_name)
    lines: list[str] = [
        "#!/usr/bin/env sh",
        "# InspectTool pure POSIX Shell / curl offline inspection script",
        "# Zero Python / zero jq required. Uses curl (plus optional ipmitool / sshpass+ssh).",
        "set -u",
        "",
        'DIR="$(cd "$(dirname "$0")" && pwd)"',
        'cd "$DIR" || exit 1',
        f"CUSTOMER_NAME={_sh_sq(customer_name)}",
        f"ARCHIVE_PREFIX={_sh_sq(safe_cust)}",
        f"TIMEOUT={int(timeout)}",
        'OUT_ROOT="$DIR/output"',
        "",
        'while [ $# -gt 0 ]; do',
        '    case "$1" in',
        '        --timeout) shift; TIMEOUT="${1:-25}" ;;',
        '        --output-dir) shift; OUT_ROOT="${1:-$DIR/output}" ;;',
        '    esac',
        '    shift',
        'done',
        "",
        'if ! command -v curl >/dev/null 2>&1; then',
        '    echo "[ERROR] curl not found. Please install curl or use ./run_linux.sh instead."',
        '    exit 1',
        'fi',
        "",
        'IPMI_BIN=""',
        'if [ -x "$DIR/runtime/ipmitool/ipmitool" ]; then',
        '    IPMI_BIN="$DIR/runtime/ipmitool/ipmitool"',
        'elif command -v ipmitool >/dev/null 2>&1; then',
        '    IPMI_BIN="$(command -v ipmitool)"',
        'fi',
        'HAS_SSHPASS=0',
        'if command -v ssh >/dev/null 2>&1 && command -v sshpass >/dev/null 2>&1; then',
        '    HAS_SSHPASS=1',
        'fi',
        "",
        'DATE_STR="$(date +%Y-%m-%d)"',
        'TIME_STR="$(date +%H-%M-%S)"',
        'TS_TAG="$(date +%Y%m%d_%H%M%S)"',
        'STARTED_AT="$(date "+%Y-%m-%d %H:%M:%S")"',
        'RUN_DIR="$OUT_ROOT/$DATE_STR/$TIME_STR"',
        'RAW_ROOT="$RUN_DIR/raw"',
        'mkdir -p "$RAW_ROOT"',
        'TMP_DIR="$(mktemp -d 2>/dev/null || (mkdir -p "$RUN_DIR/.tmp_curl" && echo "$RUN_DIR/.tmp_curl"))"',
        'trap \'rm -rf "$TMP_DIR"\' EXIT INT TERM',
        "",
        'SUMMARY_FILE="$RUN_DIR/summary.txt"',
        'MANIFEST_DEVS="$TMP_DIR/manifest_devs.txt"',
        ': > "$MANIFEST_DEVS"',
        "",
        'TOT_DEV=0',
        'CNT_OK=0',
        'CNT_FAIL=0',
        'CNT_SKIP=0',
        "",
        'echo "================================================================"',
        'echo "  InspectTool Pure Shell/curl Offline Collector"',
        'echo "  Customer : $CUSTOMER_NAME"',
        'echo "  curl     : $(command -v curl)"',
        'echo "  ipmitool : ${IPMI_BIN:-not found (optional)}"',
        'echo "  sshpass  : $([ "$HAS_SSHPASS" = "1" ] && echo ready || echo \"not found (optional)\")"',
        'echo "================================================================"',
        "",
        "# Literal password redaction using awk (safe against regex special chars)",
        "redact_file() {",
        '    _f="$1"',
        '    _sec="$2"',
        '    [ -f "$_f" ] || return 0',
        '    [ "${#_sec}" -ge 3 ] || return 0',
        '    if command -v awk >/dev/null 2>&1; then',
        '        SEC="$_sec" awk \'{ s=ENVIRON["SEC"]; while ((i=index($0, s))>0) { $0=substr($0,1,i-1)"******"substr($0,i+length(s)) } print }\' "$_f" > "$_f.red" && mv "$_f.red" "$_f"',
        '    fi',
        '}',
        "",
        "extract_first_id() {",
        '    _file="$1"',
        '    [ -f "$_file" ] || { echo ""; return; }',
        '    tr -d "\\r\\n" < "$_file" | grep -o \'"@odata\\.id"[[:space:]]*:[[:space:]]*"[^"]*"\' | head -n 1 | sed \'s/.*"\\([^"]*\\)"$/\\1/\'',
        '}',
        "",
        "extract_member_ids() {",
        '    _file="$1"',
        '    _limit="$2"',
        '    [ -f "$_file" ] || return 0',
        '    # Grab @odata.id entries inside Members (skip the collection self @odata.id on line 1)',
        '    tr -d "\\r" < "$_file" | grep -o \'"@odata\\.id"[[:space:]]*:[[:space:]]*"[^"]*"\' | sed \'s/.*"\\([^"]*\\)"$/\\1/\' | awk \'NR>1 && !seen[$0]++ { print }\' | head -n "$_limit"',
        '}',
        "",
        "RF_BASE=''",
        "RF_AUTH_MODE=''",
        "RF_USER_CFG=''",
        "RF_TOKEN=''",
        "RF_SESSION_URI=''",
        "SYS_ID='1'",
        "CH_ID='1'",
        "MGR_ID='1'",
        "",
        "rf_http_get() {",
        '    _uri="$1"',
        '    _out="$2"',
        '    _hdr="$TMP_DIR/resp_hdr.txt"',
        '    : > "$_hdr"',
        '    if [ "$RF_AUTH_MODE" = "token" ] && [ -n "$RF_TOKEN" ]; then',
        '        _hc="$(curl -k -sS -L --connect-timeout 10 --max-time "$TIMEOUT" -H "Accept: application/json" -H "X-Auth-Token: $RF_TOKEN" -D "$_hdr" -o "$_out" -w "%{http_code}" "${RF_BASE}${_uri}" 2>"$TMP_DIR/curl_err.txt")"',
        '        printf \'%s\' "${_hc:-000}"',
        '    else',
        '        _hc="$(printf \'user = "%s"\\n\' "$RF_USER_CFG" | curl -k -sS -L --connect-timeout 10 --max-time "$TIMEOUT" --config - -H "Accept: application/json" -D "$_hdr" -o "$_out" -w "%{http_code}" "${RF_BASE}${_uri}" 2>"$TMP_DIR/curl_err.txt")"',
        '        printf \'%s\' "${_hc:-000}"',
        '    fi',
        '}',
        "",
        "rf_connect() {",
        '    RF_BASE="https://$1:$2"',
        '    RF_USER_CFG="$3"',
        '    _login_json="$4"',
        '    RF_AUTH_MODE="basic"',
        '    RF_TOKEN=""',
        '    RF_SESSION_URI=""',
        '    _probe="$TMP_DIR/rf_probe.json"',
        '    _code="$(rf_http_get "/redfish/v1/Systems" "$_probe")"',
        '    if [ "$_code" = "401" ] && [ -n "$_login_json" ]; then',
        '        _hdr="$TMP_DIR/sess_hdr.txt"',
        '        : > "$_hdr"',
        '        _scode="$(printf \'%s\' "$_login_json" | curl -k -sS --connect-timeout 10 --max-time "$TIMEOUT" -X POST -H "Content-Type: application/json" -H "Accept: application/json" -D "$_hdr" --data-binary @- -o "$TMP_DIR/sess_body.json" -w "%{http_code}" "${RF_BASE}/redfish/v1/SessionService/Sessions" 2>"$TMP_DIR/curl_err.txt")"',
        '        _scode="${_scode:-000}"',
        '        if [ "$_scode" = "200" ] || [ "$_scode" = "201" ]; then',
        '            RF_TOKEN="$(grep -i "^x-auth-token:" "$_hdr" | head -n 1 | sed "s/^[^:]*:[[:space:]]*//" | tr -d "\\r\\n")"',
        '            RF_SESSION_URI="$(grep -i "^location:" "$_hdr" | head -n 1 | sed "s/^[^:]*:[[:space:]]*//" | tr -d "\\r\\n")"',
        '            if [ -n "$RF_TOKEN" ]; then',
        '                RF_AUTH_MODE="token"',
        '                _code="200"',
        '            fi',
        '        else',
        '            RF_AUTH_MODE="fail"',
        '            DEV_CONN_ERR="Redfish auth failed (HTTP $_scode)"',
        '            return 1',
        '        fi',
        '    elif [ "$_code" = "000" ] || [ "$_code" -ge 400 ] 2>/dev/null; then',
        '        if [ "$_code" != "404" ]; then',
        '            RF_AUTH_MODE="fail"',
        '            _cerr="$(tr "\\r\\n" " " < "$TMP_DIR/curl_err.txt" 2>/dev/null)"',
        '            DEV_CONN_ERR="Redfish connect failed (HTTP $_code) $_cerr"',
        '            return 1',
        '        fi',
        '    fi',
        '    # Discover system_id / chassis_id / manager_id',
        '    SYS_ID="1"; CH_ID="1"; MGR_ID="1"',
        '    _c="$(rf_http_get "/redfish/v1/Systems" "$TMP_DIR/d_sys.json")"',
        '    if [ "$_c" = "200" ]; then',
        '        _m="$(extract_member_ids "$TMP_DIR/d_sys.json" 1)"',
        '        [ -n "$_m" ] && SYS_ID="${_m##*/}"',
        '    fi',
        '    _c="$(rf_http_get "/redfish/v1/Chassis" "$TMP_DIR/d_ch.json")"',
        '    if [ "$_c" = "200" ]; then',
        '        _m="$(extract_member_ids "$TMP_DIR/d_ch.json" 1)"',
        '        [ -n "$_m" ] && CH_ID="${_m##*/}"',
        '    fi',
        '    _c="$(rf_http_get "/redfish/v1/Managers" "$TMP_DIR/d_mgr.json")"',
        '    if [ "$_c" = "200" ]; then',
        '        _m="$(extract_member_ids "$TMP_DIR/d_mgr.json" 1)"',
        '        [ -n "$_m" ] && MGR_ID="${_m##*/}"',
        '    fi',
        '    return 0',
        '}',
        "",
        "rf_close() {",
        '    if [ "$RF_AUTH_MODE" = "token" ] && [ -n "$RF_SESSION_URI" ] && [ -n "$RF_TOKEN" ]; then',
        '        case "$RF_SESSION_URI" in',
        '            http*) _del_url="$RF_SESSION_URI" ;;',
        '            *) _del_url="${RF_BASE}${RF_SESSION_URI}" ;;',
        '        esac',
        '        curl -k -sS --max-time 5 -X DELETE -H "X-Auth-Token: $RF_TOKEN" "$_del_url" >/dev/null 2>&1 || true',
        '    fi',
        '}',
        "",
        "resolve_uri() {",
        '    _u="$1"',
        '    _u="${_u#GET }"; _u="${_u#get }"',
        '    _u="$(printf \'%s\' "$_u" | sed "s|{system_id}|$SYS_ID|g; s|{chassis_id}|$CH_ID|g; s|{manager_id}|$MGR_ID|g")"',
        '    printf \'%s\' "$_u"',
        '}',
        "",
        "rf_run_wildcard() {",
        '    _uri="$1"; _dev_raw="$2"; _cmd_id="$3"; _txt="$4"; _secret="$5"',
        '    _prefix="${_uri%%\\**}"',
        '    _prefix="${_prefix%/}"',
        '    _rest="${_uri#*\\*}"',
        '    _col="$TMP_DIR/wc_col.json"',
        '    _cc="$(rf_http_get "$_prefix" "$_col")"',
        '    if [ "$_cc" != "200" ]; then',
        '        return 2',
        '    fi',
        '    _idx=0',
        '    for _oid in $(extract_member_ids "$_col" 24); do',
        '        _idx=$((_idx + 1))',
        '        _sub="${_oid%/}${_rest}"',
        '        _subfile="$_dev_raw/${_cmd_id}__${_idx}.json"',
        '        _sc="$(rf_http_get "$_sub" "$_subfile")"',
        '        if [ "$_sc" = "200" ]; then',
        '            redact_file "$_subfile" "$_secret"',
        '            printf \'\\n/* %s */\\n\' "$_sub" >> "$_txt"',
        '            cat "$_subfile" >> "$_txt"',
        '            printf \'\\n\' >> "$_txt"',
        '        else',
        '            rm -f "$_subfile"',
        '            _idx=$((_idx - 1))',
        '        fi',
        '    done',
        '    [ "$_idx" -gt 0 ] && return 0 || return 2',
        '}',
        "",
        "rf_run_cmd() {",
        '    _dev_raw="$1"; _txt="$2"; _tsv="$3"; _tool_id="$4"; _cmd_id="$5"; _cmd_name="$6"; _cat="$7"; _raw_cmd="$8"; _expand="$9"; shift 9',
        '    _max_m="$1"; _secret="$2"',
        '    _uri="$(resolve_uri "$_raw_cmd")"',
        '    _t0="$(date +%s 2>/dev/null || echo 0)"',
        '    case "$_uri" in',
        '        *"*"*)',
        '            if rf_run_wildcard "$_uri" "$_dev_raw" "$_cmd_id" "$_txt" "$_secret"; then',
        '                _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '                printf \'--- [OK] %s | %s (%sms) ---\\n\' "$_cmd_name" "$_raw_cmd" "$_ms" >> "$_txt"',
        '                printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "redfish" "$_cmd_id" "ok" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "" >> "$_tsv"',
        '                DEV_OK=$((DEV_OK + 1))',
        '                return 0',
        '            fi',
        '            _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '            printf \'--- [N/A] %s | %s (not supported) ---\\n\\n\' "$_cmd_name" "$_raw_cmd" >> "$_txt"',
        '            printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "redfish" "$_cmd_id" "unsupported" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "HTTP 404/empty" >> "$_tsv"',
        '            DEV_NA=$((DEV_NA + 1))',
        '            return 0',
        '            ;;',
        '    esac',
        '    _out="$_dev_raw/${_cmd_id}.json"',
        '    _code="$(rf_http_get "$_uri" "$_out")"',
        '    if [ "$_code" = "404" ] || [ "$_code" = "405" ] || [ "$_code" = "501" ]; then',
        '        rm -f "$_out"',
        '        case "$_uri" in',
        '            */Storage)',
        '                _alt="${_uri}s"',
        '                _code="$(rf_http_get "$_alt" "$_out")"',
        '                [ "$_code" = "200" ] && _uri="$_alt"',
        '                ;;',
        '            */LogServices/*/Entries)',
        '                _alt="${_uri%%/LogServices/*}/LogServices/*/Entries"',
        '                if rf_run_wildcard "$_alt" "$_dev_raw" "$_cmd_id" "$_txt" "$_secret"; then',
        '                    _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '                    printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "redfish" "$_cmd_id" "ok" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "" >> "$_tsv"',
        '                    DEV_OK=$((DEV_OK + 1))',
        '                    return 0',
        '                fi',
        '                ;;',
        '        esac',
        '    fi',
        '    _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '    if [ "$_code" = "200" ]; then',
        '        redact_file "$_out" "$_secret"',
        '        printf \'--- [OK] %s | %s (%sms) ---\\n\' "$_cmd_name" "$_raw_cmd" "$_ms" >> "$_txt"',
        '        cat "$_out" >> "$_txt"',
        '        printf \'\\n\\n\' >> "$_txt"',
        '        if [ "$_expand" = "1" ]; then',
        '            _eidx=0',
        '            for _oid in $(extract_member_ids "$_out" "$_max_m"); do',
        '                _eidx=$((_eidx + 1))',
        '                _ef="$_dev_raw/${_cmd_id}__${_eidx}.json"',
        '                _ec="$(rf_http_get "$_oid" "$_ef")"',
        '                if [ "$_ec" = "200" ]; then',
        '                    redact_file "$_ef" "$_secret"',
        '                    printf \'/* %s */\\n\' "$_oid" >> "$_txt"',
        '                    cat "$_ef" >> "$_txt"',
        '                    printf \'\\n\' >> "$_txt"',
        '                else',
        '                    rm -f "$_ef"',
        '                    _eidx=$((_eidx - 1))',
        '                fi',
        '            done',
        '        fi',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "redfish" "$_cmd_id" "ok" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "${_cmd_id}.json" >> "$_tsv"',
        '        DEV_OK=$((DEV_OK + 1))',
        '    elif [ "$_code" = "404" ] || [ "$_code" = "405" ] || [ "$_code" = "501" ]; then',
        '        rm -f "$_out"',
        '        printf \'--- [N/A] %s | %s (HTTP %s) ---\\n\\n\' "$_cmd_name" "$_raw_cmd" "$_code" >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "redfish" "$_cmd_id" "unsupported" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "HTTP $_code" >> "$_tsv"',
        '        DEV_NA=$((DEV_NA + 1))',
        '    else',
        '        rm -f "$_out"',
        '        printf \'--- [ERROR] %s | %s (HTTP %s) ---\\n\\n\' "$_cmd_name" "$_raw_cmd" "$_code" >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "redfish" "$_cmd_id" "error" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "HTTP $_code" >> "$_tsv"',
        '        DEV_ERR=$((DEV_ERR + 1))',
        '    fi',
        '}',
        "",
        "ipmi_run_cmd() {",
        '    _dev_raw="$1"; _txt="$2"; _tsv="$3"; _tool_id="$4"; _cmd_id="$5"; _cmd_name="$6"; _cat="$7"; _raw_cmd="$8"; _host="$9"; shift 9',
        '    _port="$1"; _user="$2"; _pass="$3"',
        '    if [ -z "$IPMI_BIN" ]; then',
        '        printf \'--- [N/A] %s | ipmitool not installed ---\\n\\n\' "$_cmd_name" >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t0\\t%s\\n\' "$_tool_id" "ipmi" "$_cmd_id" "unsupported" "$_cat" "$_cmd_name" "$_raw_cmd" "ipmitool not installed" >> "$_tsv"',
        '        DEV_NA=$((DEV_NA + 1))',
        '        return 0',
        '    fi',
        '    _out="$_dev_raw/${_cmd_id}.txt"',
        '    _t0="$(date +%s 2>/dev/null || echo 0)"',
        '    # shellcheck disable=SC2086',
        '    if IPMI_PASSWORD="$_pass" "$IPMI_BIN" -I lanplus -H "$_host" -p "$_port" -U "$_user" -E $_raw_cmd >"$_out" 2>"$TMP_DIR/ipmi_err.txt"; then',
        '        redact_file "$_out" "$_pass"',
        '        _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '        printf \'--- [OK] %s | %s (%sms) ---\\n\' "$_cmd_name" "$_raw_cmd" "$_ms" >> "$_txt"',
        '        cat "$_out" >> "$_txt"',
        '        printf \'\\n\\n\' >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "ipmi" "$_cmd_id" "ok" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "${_cmd_id}.txt" >> "$_tsv"',
        '        DEV_OK=$((DEV_OK + 1))',
        '    else',
        '        _err="$(tr "\\r\\n" " " < "$TMP_DIR/ipmi_err.txt" 2>/dev/null)"',
        '        _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '        rm -f "$_out"',
        '        printf \'--- [ERROR] %s | %s (%s) ---\\n\\n\' "$_cmd_name" "$_raw_cmd" "$_err" >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "ipmi" "$_cmd_id" "error" "$_cat" "$_cmd_name" "$_raw_cmd" "$_ms" "$_err" >> "$_tsv"',
        '        DEV_ERR=$((DEV_ERR + 1))',
        '    fi',
        '}',
        "",
        "ssh_run_batch() {",
        '    _dev_raw="$1"; _txt="$2"; _tsv="$3"; _tool_id="$4"; _host="$5"; _port="$6"; _user="$7"; _pass="$8"; _cmds_file="$9"',
        '    if [ "$HAS_SSHPASS" != "1" ]; then',
        '        printf \'[SKIP] sshpass not installed; run ./run_linux.sh for built-in paramiko/pty SSH.\\n\\n\' >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t0\\t%s\\n\' "$_tool_id" "ssh" "ssh_skip" "unsupported" "general" "SSH batch" "ssh" "sshpass not installed" >> "$_tsv"',
        '        DEV_NA=$((DEV_NA + 1))',
        '        return 0',
        '    fi',
        '    _out="$_dev_raw/${_tool_id}_ssh.txt"',
        '    _t0="$(date +%s 2>/dev/null || echo 0)"',
        '    if SSHPASS="$_pass" sshpass -e ssh -tt -p "$_port" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 -o NumberOfPasswordPrompts=1 "${_user}@${_host}" < "$_cmds_file" >"$_out" 2>"$TMP_DIR/ssh_err.txt"; then',
        '        redact_file "$_out" "$_pass"',
        '        _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '        printf \'--- [OK] SSH batch output (%sms) ---\\n\' "$_ms" >> "$_txt"',
        '        cat "$_out" >> "$_txt"',
        '        printf \'\\n\\n\' >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "ssh" "ssh_batch" "ok" "general" "SSH 批量巡检输出" "ssh_batch" "$_ms" "${_tool_id}_ssh.txt" >> "$_tsv"',
        '        DEV_OK=$((DEV_OK + 1))',
        '    else',
        '        _err="$(tr "\\r\\n" " " < "$TMP_DIR/ssh_err.txt" 2>/dev/null)"',
        '        _ms=$(( ($(date +%s 2>/dev/null || echo 0) - _t0) * 1000 ))',
        '        rm -f "$_out"',
        '        printf \'--- [ERROR] SSH batch failed: %s ---\\n\\n\' "$_err" >> "$_txt"',
        '        printf \'%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n\' "$_tool_id" "ssh" "ssh_batch" "error" "general" "SSH 批量巡检输出" "ssh_batch" "$_ms" "$_err" >> "$_tsv"',
        '        DEV_ERR=$((DEV_ERR + 1))',
        '    fi',
        '}',
        "",
        "echo ''",
    ]

    for idx, dev in enumerate(slim_devices, start=1):
        name = str(dev.get("name") or dev.get("ip") or f"dev_{idx}")
        ip = str(dev.get("ip") or "")
        slug = f"{idx:02d}_{_safe_slug(name)}_{_safe_slug(ip or dev.get('id', ''))}"
        meta_obj = {
            "device_id": dev.get("id", f"dev_{idx}"),
            "device_name": name,
            "ip": dev.get("ssh_ip") or ip,
            "bmc_ip": ip,
            "device_type": dev.get("device_type", "server"),
            "vendor": dev.get("vendor", "通用"),
            "slug": slug,
        }
        meta_json = json.dumps(meta_obj, ensure_ascii=False)
        lines.append(f"# --- Device {idx}: {name} ({ip}) ---")
        lines.append("TOT_DEV=$((TOT_DEV + 1))")
        lines.append(f"DEV_NAME={_sh_sq(name)}")
        lines.append(f"DEV_IP={_sh_sq(ip)}")
        lines.append(f"DEV_SLUG={_sh_sq(slug)}")
        lines.append('DEV_RAW="$RAW_ROOT/$DEV_SLUG"')
        lines.append('DEV_TXT="$RUN_DIR/${DEV_SLUG}.txt"')
        lines.append('DEV_TSV="$DEV_RAW/results.tsv"')
        lines.append('mkdir -p "$DEV_RAW"')
        lines.append(f"printf '%s\\n' {_sh_sq(meta_json)} > \"$DEV_RAW/meta.json\"")
        lines.append(': > "$DEV_TSV"')
        lines.append('DEV_OK=0; DEV_NA=0; DEV_ERR=0; DEV_CONN_ERR=""')
        lines.append('echo "[$TOT_DEV] $DEV_NAME ($DEV_IP) ..."')
        lines.append('printf "==============================================================================\\n设备名称   : %s\\n管理/带外IP: %s\\n巡检时间   : %s\\n==============================================================================\\n\\n" "$DEV_NAME" "$DEV_IP" "$STARTED_AT" > "$DEV_TXT"')

        if not ip and not dev.get("ssh_ip"):
            lines.append('DEV_STATUS="skipped"; CNT_SKIP=$((CNT_SKIP + 1))')
            lines.append('printf "[跳过] 未填写 BMC/带外IP\\n" >> "$DEV_TXT"')
            lines.append('echo "    -> 跳过 (未填写 IP)"')
            lines.append('printf "  - [skipped] %s () 无 IP\\n" "$DEV_NAME" >> "$MANIFEST_DEVS"')
            lines.append("")
            continue

        tool_ids = [t for t in (dev.get("tool_ids") or []) if t in tool_map]
        if not tool_ids:
            lines.append('DEV_STATUS="skipped"; CNT_SKIP=$((CNT_SKIP + 1))')
            lines.append('printf "[跳过] 未匹配到可用指令集或账号\\n" >> "$DEV_TXT"')
            lines.append('echo "    -> 跳过 (无匹配指令集/账号)"')
            lines.append('printf "  - [skipped] %s (%s) 无匹配指令集\\n" "$DEV_NAME" "$DEV_IP" >> "$MANIFEST_DEVS"')
            lines.append("")
            continue

        for tid in tool_ids:
            tool = tool_map[tid]
            proto = str(tool.get("protocol") or "ssh")
            tname = str(tool.get("name") or tid)
            creds = dev.get(proto) if isinstance(dev.get(proto), dict) else {}
            host = _resolve_protocol_host(dev, proto)
            user = str(creds.get("user") or "")
            pwd = str(creds.get("password") or "")
            port = int(creds.get("port") or (443 if proto == "redfish" else (623 if proto == "ipmi" else 22)))
            enabled_cmds = [c for c in (tool.get("commands") or []) if c.get("enabled", True)]
            if not enabled_cmds or not user:
                continue

            lines.append('if [ "$DEV_OK" -eq 0 ]; then')
            lines.append(f"  printf '### 指令集: %s (%s) | 协议: %s\\n' {_sh_sq(tname)} {_sh_sq(tid)} {_sh_sq(proto)} >> \"$DEV_TXT\"")
            if proto == "redfish":
                user_cfg = f"{_curl_cfg_esc(user)}:{_curl_cfg_esc(pwd)}"
                login_json = f'{{"UserName":"{_json_str_esc(user)}","Password":"{_json_str_esc(pwd)}"}}'
                lines.append(f"  if rf_connect {_sh_sq(host)} {_sh_sq(port)} {_sh_sq(user_cfg)} {_sh_sq(login_json)}; then")
                for cmd in enabled_cmds:
                    cid = _safe_slug(cmd.get("id") or "cmd")
                    cname = str(cmd.get("name") or cid)
                    cat = str(cmd.get("category") or "general")
                    raw_cmd = str(cmd.get("command") or "")
                    exp = "1" if cmd.get("expand_members") else "0"
                    max_m = int(cmd.get("max_members") or 32)
                    lines.append(
                        f"    rf_run_cmd \"$DEV_RAW\" \"$DEV_TXT\" \"$DEV_TSV\" {_sh_sq(tid)} {_sh_sq(cid)} "
                        f"{_sh_sq(cname)} {_sh_sq(cat)} {_sh_sq(raw_cmd)} {_sh_sq(exp)} {_sh_sq(max_m)} {_sh_sq(pwd)}"
                    )
                lines.append("    rf_close")
                lines.append("  else")
                lines.append('    printf "[连接失败] %s\\n\\n" "$DEV_CONN_ERR" >> "$DEV_TXT"')
                lines.append(f"    printf '%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t0\\t%s\\n' {_sh_sq(tid)} 'redfish' 'conn_err' 'error' 'system' '连接' '' \"$DEV_CONN_ERR\" >> \"$DEV_TSV\"")
                lines.append("  fi")
            elif proto == "ipmi":
                for cmd in enabled_cmds:
                    cid = _safe_slug(cmd.get("id") or "cmd")
                    cname = str(cmd.get("name") or cid)
                    cat = str(cmd.get("category") or "general")
                    raw_cmd = str(cmd.get("command") or "")
                    lines.append(
                        f"  ipmi_run_cmd \"$DEV_RAW\" \"$DEV_TXT\" \"$DEV_TSV\" {_sh_sq(tid)} {_sh_sq(cid)} "
                        f"{_sh_sq(cname)} {_sh_sq(cat)} {_sh_sq(raw_cmd)} {_sh_sq(host)} {_sh_sq(port)} {_sh_sq(user)} {_sh_sq(pwd)}"
                    )
            elif proto == "ssh":
                init_cmds = [str(x).strip() for x in (tool.get("ssh_init_commands") or []) if str(x).strip()]
                batch_lines = [*init_cmds, *[str(c.get("command") or "").strip() for c in enabled_cmds if str(c.get("command") or "").strip()], "quit", "exit"]
                batch_str = "\n".join(batch_lines) + "\n"
                lines.append('  SSH_CMDS="$TMP_DIR/ssh_cmds.txt"')
                lines.append(f"  printf '%s' {_sh_sq(batch_str)} > \"$SSH_CMDS\"")
                lines.append(
                    f"  ssh_run_batch \"$DEV_RAW\" \"$DEV_TXT\" \"$DEV_TSV\" {_sh_sq(tid)} "
                    f"{_sh_sq(host)} {_sh_sq(port)} {_sh_sq(user)} {_sh_sq(pwd)} \"$SSH_CMDS\""
                )
            lines.append("fi")

        lines.append('if [ "$DEV_OK" -gt 0 ]; then')
        lines.append('    DEV_STATUS="success"; CNT_OK=$((CNT_OK + 1))')
        lines.append('    echo "    -> 成功 (采集 $DEV_OK 项)"')
        lines.append('else')
        lines.append('    DEV_STATUS="failed"; CNT_FAIL=$((CNT_FAIL + 1))')
        lines.append('    echo "    -> 失败 ($DEV_CONN_ERR)"')
        lines.append('fi')
        lines.append('printf "  - [%s] %s (%s) OK=%s N/A=%s ERR=%s %s\\n" "$DEV_STATUS" "$DEV_NAME" "$DEV_IP" "$DEV_OK" "$DEV_NA" "$DEV_ERR" "$DEV_CONN_ERR" >> "$MANIFEST_DEVS"')
        lines.append("")

    lines.extend([
        'FINISHED_AT="$(date "+%Y-%m-%d %H:%M:%S")"',
        'cat > "$RUN_DIR/manifest.json" <<EOF',
        '{',
        '  "job_id": "shell_${TS_TAG}",',
        '  "source": "portable_shell",',
        '  "portable_bundle": true,',
        f'  "customer_name": "{_json_str_esc(customer_name)}",',
        '  "date_str": "${DATE_STR}",',
        '  "time_str": "${TIME_STR}",',
        '  "started_at": "${STARTED_AT}",',
        '  "finished_at": "${FINISHED_AT}",',
        '  "total": ${TOT_DEV},',
        '  "succeeded": ${CNT_OK},',
        '  "partial": 0,',
        '  "failed": ${CNT_FAIL},',
        '  "skipped": ${CNT_SKIP}',
        '}',
        'EOF',
        "",
        '{',
        '  echo "客户名称: $CUSTOMER_NAME"',
        '  echo "巡检时间: $STARTED_AT ~ $FINISHED_AT"',
        '  echo "统计结果: 共 $TOT_DEV 台 | 成功 $CNT_OK | 失败 $CNT_FAIL | 跳过 $CNT_SKIP"',
        '  echo ""',
        '  echo "设备明细:"',
        '  cat "$MANIFEST_DEVS"',
        '} > "$SUMMARY_FILE"',
        "",
        'ARCHIVE_PATH="$OUT_ROOT/${ARCHIVE_PREFIX}_巡检日志_${TS_TAG}.tar.gz"',
        '(cd "$OUT_ROOT" && tar -czf "$ARCHIVE_PATH" "$DATE_STR/$TIME_STR")',
        'echo ""',
        'echo "================================================================"',
        'echo "Done! Succeeded: $CNT_OK | Failed: $CNT_FAIL | Skipped: $CNT_SKIP"',
        'echo "Archive (redacted, no credentials): $ARCHIVE_PATH"',
        'echo "Import this .tar.gz in InspectTool -> 诊断日志与导入 to generate Word report."',
        'echo "================================================================"',
    ])
    return ("\n".join(lines) + "\n").encode("utf-8")


def generate_windows_curl_bat() -> bytes:
    """Pure ASCII + CRLF batch wrapper invoking inspect_curl.ps1."""
    content = (
        "@echo off\r\n"
        "title InspectTool PowerShell/curl Offline Collector\r\n"
        "cd /d \"%~dp0\"\r\n"
        "powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%~dp0inspect_curl.ps1\" %*\r\n"
        "echo.\r\n"
        "pause\r\n"
    )
    return content.encode("ascii")


def generate_windows_curl_ps1(
    customer_name: str,
    slim_devices: list[dict[str, Any]],
    tool_map: dict[str, dict[str, Any]],
    timeout: int = 25,
) -> bytes:
    """Generate a UTF-8-BOM PowerShell 5.1+ script using curl.exe (with Invoke-RestMethod fallback)."""
    safe_cust = _safe_customer_slug(customer_name)

    target_blocks: list[str] = []
    for idx, dev in enumerate(slim_devices, start=1):
        name = str(dev.get("name") or dev.get("ip") or f"dev_{idx}")
        ip = str(dev.get("ip") or "")
        ssh_ip = str(dev.get("ssh_ip") or ip)
        slug = f"{idx:02d}_{_safe_slug(name)}_{_safe_slug(ip or dev.get('id', ''))}"
        tool_entries: list[str] = []
        for tid in (dev.get("tool_ids") or []):
            tool = tool_map.get(tid)
            if not tool:
                continue
            proto = str(tool.get("protocol") or "ssh")
            creds = dev.get(proto) if isinstance(dev.get(proto), dict) else {}
            user = str(creds.get("user") or "")
            pwd = str(creds.get("password") or "")
            port = int(creds.get("port") or (443 if proto == "redfish" else (623 if proto == "ipmi" else 22)))
            cmds = [c for c in (tool.get("commands") or []) if c.get("enabled", True)]
            if not cmds or not user:
                continue
            cmd_items = []
            for c in cmds:
                cmd_items.append(
                    f"@{{ id={_ps_sq(c.get('id', 'cmd'))}; name={_ps_sq(c.get('name', 'cmd'))}; "
                    f"category={_ps_sq(c.get('category', 'general'))}; command={_ps_sq(c.get('command', ''))}; "
                    f"expand=${'true' if c.get('expand_members') else 'false'}; max_members={int(c.get('max_members') or 32)} }}"
                )
            init_items = ",".join(_ps_sq(x) for x in (tool.get("ssh_init_commands") or []) if str(x).strip())
            tool_entries.append(
                f"      @{{ tool_id={_ps_sq(tid)}; tool_name={_ps_sq(tool.get('name', tid))}; protocol={_ps_sq(proto)}; "
                f"host={_ps_sq(_resolve_protocol_host(dev, proto))}; port={port}; user={_ps_sq(user)}; password={_ps_sq(pwd)}; "
                f"init=@({init_items}); commands=@(\n        " + ",\n        ".join(cmd_items) + "\n      ) }"
            )
        block = (
            f"  @{{\n"
            f"    id={_ps_sq(dev.get('id', f'dev_{idx}'))}; name={_ps_sq(name)}; ip={_ps_sq(ssh_ip)}; bmc_ip={_ps_sq(ip)}; slug={_ps_sq(slug)};\n"
            f"    device_type={_ps_sq(dev.get('device_type', 'server'))}; vendor={_ps_sq(dev.get('vendor', '通用'))};\n"
            f"    tools=@(\n" + (",\n".join(tool_entries) if tool_entries else "") + "\n    )\n"
            "  }"
        )
        target_blocks.append(block)

    targets_ps = "@(\n" + ",\n".join(target_blocks) + "\n)"

    script = f"""param(
  [int]$Timeout = {int(timeout)},
  [string]$OutputRoot = ""
)
$ErrorActionPreference = 'Continue'
$Dir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $OutputRoot) {{ $OutputRoot = Join-Path $Dir 'output' }}
$CustomerName = {_ps_sq(customer_name)}
$ArchivePrefix = {_ps_sq(safe_cust)}

# Enable TLS 1.2 & trust self-signed BMC certs on PowerShell 5.1 fallback
try {{ [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls11 -bor [Net.SecurityProtocolType]::Tls }} catch {{}}
if (-not ("TrustAllCertsPolicy" -as [type])) {{
  Add-Type -TypeDefinition @"
using System.Net;
using System.Security.Cryptography.X509Certificates;
public class TrustAllCertsPolicy : ICertificatePolicy {{
  public bool CheckValidationResult(ServicePoint sp, X509Certificate cert, WebRequest req, int problem) {{ return true; }}
}}
"@ -ErrorAction SilentlyContinue
}}
try {{ [Net.ServicePointManager]::CertificatePolicy = New-Object TrustAllCertsPolicy }} catch {{}}

$CurlCmd = Get-Command curl.exe -ErrorAction SilentlyContinue
$UseCurl = ($null -ne $CurlCmd)
$IpmiExe = Join-Path $Dir 'runtime\\ipmitool\\ipmitool.exe'
if (-not (Test-Path $IpmiExe)) {{
  $g = Get-Command ipmitool.exe -ErrorAction SilentlyContinue
  if ($g) {{ $IpmiExe = $g.Source }} else {{ $IpmiExe = '' }}
}}
$PlinkCmd = Get-Command plink.exe -ErrorAction SilentlyContinue
$PlinkExe = if ($PlinkCmd) {{ $PlinkCmd.Source }} else {{ '' }}

$Now = Get-Date
$DateStr = $Now.ToString('yyyy-MM-dd')
$TimeStr = $Now.ToString('HH-mm-ss')
$TsTag = $Now.ToString('yyyyMMdd_HHmmss')
$StartedAt = $Now.ToString('yyyy-MM-dd HH:mm:ss')
$RunDir = Join-Path $OutputRoot (Join-Path $DateStr $TimeStr)
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null

Write-Host "================================================================"
Write-Host "  InspectTool Pure PowerShell/curl Offline Collector"
Write-Host "  Customer : $CustomerName"
Write-Host "  HTTP     : $(if ($UseCurl) {{ 'curl.exe (' + $CurlCmd.Source + ')' }} else {{ 'Invoke-RestMethod (built-in)' }})"
Write-Host "  ipmitool : $(if ($IpmiExe) {{ $IpmiExe }} else {{ 'not found (optional)' }})"
Write-Host "  plink    : $(if ($PlinkExe) {{ $PlinkExe }} else {{ 'not found (use run_windows.bat for SSH)' }})"
Write-Host "================================================================"

function Hide-Secret([string]$Text, [string]$Secret) {{
  if (-not $Text) {{ return '' }}
  if ($Secret -and $Secret.Length -ge 3) {{ return $Text.Replace($Secret, '******') }}
  return $Text
}}

function Invoke-RfHttp([string]$Method, [string]$Url, [string]$User, [string]$Pass, [string]$Token, [string]$Body) {{
  if ($UseCurl) {{
    $hdrFile = [IO.Path]::GetTempFileName()
    $outFile = [IO.Path]::GetTempFileName()
    try {{
      $cfgLines = @()
      if ($Token) {{
        $cfgLines += 'header = "X-Auth-Token: ' + $Token.Replace('\\','\\\\').Replace('"','\\"') + '"'
      }} elseif ($User) {{
        $uEsc = ($User + ':' + $Pass).Replace('\\','\\\\').Replace('"','\\"')
        $cfgLines += 'user = "' + $uEsc + '"'
      }}
      $curlArgs = @('-k','-sS','-L','--connect-timeout','10','--max-time',"$Timeout",'-X',$Method,'-H','Accept: application/json','-D',$hdrFile,'-o',$outFile,'-w','%{{http_code}}','--config','-',$Url)
      if ($Body) {{
        $bodyFile = [IO.Path]::GetTempFileName()
        [IO.File]::WriteAllText($bodyFile, $Body, (New-Object Text.UTF8Encoding($false)))
        $curlArgs = @('-k','-sS','-L','--connect-timeout','10','--max-time',"$Timeout",'-X',$Method,'-H','Accept: application/json','-H','Content-Type: application/json','--data-binary',"@$bodyFile",'-D',$hdrFile,'-o',$outFile,'-w','%{{http_code}}','--config','-',$Url)
      }} else {{ $bodyFile = '' }}
      $code = ($cfgLines -join "`n") | & $CurlCmd.Source @curlArgs 2>$null
      $txt = if (Test-Path $outFile) {{ [IO.File]::ReadAllText($outFile, [Text.Encoding]::UTF8) }} else {{ '' }}
      $hdrs = if (Test-Path $hdrFile) {{ [IO.File]::ReadAllText($hdrFile, [Text.Encoding]::UTF8) }} else {{ '' }}
      if ($bodyFile -and (Test-Path $bodyFile)) {{ Remove-Item $bodyFile -Force -ErrorAction SilentlyContinue }}
      $codeInt = 0
      [int]::TryParse(($code | Out-String).Trim(), [ref]$codeInt) | Out-Null
      return @{{ code=$codeInt; body=$txt; headers=$hdrs }}
    }} finally {{
      Remove-Item $hdrFile,$outFile -Force -ErrorAction SilentlyContinue
    }}
  }} else {{
    $headers = @{{ Accept='application/json' }}
    if ($Token) {{ $headers['X-Auth-Token'] = $Token }}
    elseif ($User) {{
      $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("$User`:$Pass"))
      $headers['Authorization'] = "Basic $b64"
    }}
    try {{
      $params = @{{ Uri=$Url; Method=$Method; Headers=$headers; TimeoutSec=$Timeout; UseBasicParsing=$true }}
      if ($Body) {{ $params['Body'] = $Body; $params['ContentType'] = 'application/json' }}
      $resp = Invoke-WebRequest @params
      $hdrText = ($resp.Headers.Keys | ForEach-Object {{ "$_`: $($resp.Headers[$_])" }}) -join "`r`n"
      return @{{ code=[int]$resp.StatusCode; body=[string]$resp.Content; headers=$hdrText }}
    }} catch {{
      $status = 0
      $ebody = ''
      if ($_.Exception.Response) {{
        try {{ $status = [int]$_.Exception.Response.StatusCode }} catch {{}}
        try {{
          $sr = New-Object IO.StreamReader($_.Exception.Response.GetResponseStream())
          $ebody = $sr.ReadToEnd(); $sr.Close()
        }} catch {{}}
      }}
      return @{{ code=$status; body=$ebody; headers='' }}
    }}
  }}
}}

function Find-RfLink($Obj, [string]$Seg) {{
  if (-not ($Obj -is [PSCustomObject])) {{ return '' }}
  $s = $Seg.ToLower()
  $vars = @($s, ($s + 's'), $s.TrimEnd('s'), ($s + 'es'))
  foreach ($p in $Obj.PSObject.Properties) {{
    if (($vars -contains $p.Name.ToLower()) -and ($p.Value -is [PSCustomObject]) -and $p.Value.'@odata.id') {{
      return [string]$p.Value.'@odata.id'
    }}
  }}
  return ''
}}

function Invoke-RfSmartGet([string]$Base, [string]$Uri, [string]$User, [string]$Pass, [string]$Token, [int]$Depth = 0) {{
  $res = Invoke-RfHttp 'GET' ($Base + $Uri) $User $Pass $Token ''
  if ($res.code -ge 200 -and $res.code -lt 300) {{
    return @{{ ok=$true; code=$res.code; uri=$Uri; obj=($res.body | ConvertFrom-Json); raw=$res.body }}
  }}
  if ($res.code -in @(404, 405, 501)) {{
    if ($Uri -match '/LogServices/.+/Entries$' -and $Uri -notmatch '\\*') {{
      $wc = ($Uri -split '/LogServices/')[0] + '/LogServices/*/Entries'
      return (Invoke-RfWildcard $Base $wc $User $Pass $Token)
    }}
    if ($Depth -lt 2 -and ($Uri.TrimEnd('/').Split('/').Count -gt 4)) {{
      $idx = $Uri.TrimEnd('/').LastIndexOf('/')
      $parent = $Uri.Substring(0, $idx)
      $seg = $Uri.TrimEnd('/').Substring($idx + 1)
      $pRes = Invoke-RfSmartGet $Base $parent $User $Pass $Token ($Depth + 1)
      if ($pRes.ok) {{
        $link = Find-RfLink $pRes.obj $seg
        if ($link -and ($link.TrimEnd('/') -ne $Uri.TrimEnd('/'))) {{
          $r2 = Invoke-RfHttp 'GET' ($Base + $link) $User $Pass $Token ''
          if ($r2.code -ge 200 -and $r2.code -lt 300) {{
            return @{{ ok=$true; code=$r2.code; uri=$link; obj=($r2.body | ConvertFrom-Json); raw=$r2.body }}
          }}
        }}
      }}
    }}
    return @{{ ok=$false; unsupported=$true; code=$res.code; uri=$Uri; err="HTTP $($res.code)" }}
  }}
  return @{{ ok=$false; unsupported=$false; code=$res.code; uri=$Uri; err="HTTP $($res.code)" }}
}}

function Invoke-RfWildcard([string]$Base, [string]$Uri, [string]$User, [string]$Pass, [string]$Token) {{
  $parts = $Uri -split '\\*', 2
  $prefix = $parts[0].TrimEnd('/')
  $rest = $parts[1]
  $col = Invoke-RfSmartGet $Base $prefix $User $Pass $Token
  if (-not $col.ok -or -not $col.obj.Members) {{
    return @{{ ok=$false; unsupported=$true; code=404; uri=$Uri; err="未匹配到资源" }}
  }}
  $items = @()
  foreach ($m in ($col.obj.Members | Select-Object -First 24)) {{
    $oid = [string]$m.'@odata.id'
    if (-not $oid) {{ continue }}
    $sub = $oid.TrimEnd('/') + $rest
    $sr = Invoke-RfSmartGet $Base $sub $User $Pass $Token
    if ($sr.ok) {{
      $items += $sr.obj
    }}
  }}
  if ($items.Count -eq 0) {{
    return @{{ ok=$false; unsupported=$true; code=404; uri=$Uri; err="未匹配到有效子资源" }}
  }}
  $wrapped = [PSCustomObject]@{{ '@odata.id'=$Uri; MembersCount=$items.Count; ExpandedMembers=$items }}
  return @{{ ok=$true; code=200; uri=$Uri; obj=$wrapped; raw=($wrapped | ConvertTo-Json -Depth 12) }}
}}

$Targets = {targets_ps}
$ManifestDevs = @()
$CntOk = 0; $CntFail = 0; $CntSkip = 0
$Idx = 0

foreach ($dev in $Targets) {{
  $Idx++
  $devAddr = if ($dev.bmc_ip) {{ $dev.bmc_ip }} else {{ $dev.ip }}
  Write-Host "[$Idx/$($Targets.Count)] $($dev.name) ($devAddr) ..."
  $jsonPath = Join-Path $RunDir ($dev.slug + '.json')
  $txtPath = Join-Path $RunDir ($dev.slug + '.txt')
  $txtLines = @(
    "==============================================================================",
    "设备名称   : $($dev.name)",
    "管理/带外IP: $devAddr",
    "巡检时间   : $StartedAt",
    "==============================================================================",
    ""
  )

  if (-not $devAddr -or $dev.tools.Count -eq 0) {{
    $reason = if (-not $devAddr) {{ '尚未填写 BMC/带外IP' }} else {{ '未匹配到指令集或账号' }}
    $CntSkip++
    Write-Host "    -> 跳过 ($reason)"
    $txtLines += "[跳过] $reason"
    [IO.File]::WriteAllText($txtPath, ($txtLines -join "`r`n"), (New-Object Text.UTF8Encoding($false)))
    $rec = [PSCustomObject]@{{ device_id=$dev.id; device_name=$dev.name; ip=$dev.ip; bmc_ip=$dev.bmc_ip; device_type=$dev.device_type; vendor=$dev.vendor; inspected_at=$StartedAt; status='skipped'; error=$reason; commands_ok=0; commands_failed=0; commands_unsupported=0; tool_runs=@(); raw_txt_file=($dev.slug+'.txt'); raw_json_file=($dev.slug+'.json') }}
    [IO.File]::WriteAllText($jsonPath, ($rec | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding($false)))
    $ManifestDevs += [PSCustomObject]@{{ device_id=$dev.id; device_name=$dev.name; ip=$devAddr; status='skipped'; commands_ok=0; error=$reason }}
    continue
  }}

  $toolRuns = @()
  $totOk = 0; $totErr = 0; $totNa = 0
  foreach ($tool in $dev.tools) {{
    if ($totOk -gt 0) {{ break }}
    $txtLines += "### 指令集: $($tool.tool_name) ($($tool.tool_id)) | 协议: $($tool.protocol)"
    $connErr = ''
    $cmdResults = @()
    $proto = $tool.protocol

    if ($proto -eq 'redfish') {{
      $base = "https://$($tool.host):$($tool.port)"
      $token = ''
      $sessUri = ''
      $probe = Invoke-RfHttp 'GET' ($base + '/redfish/v1/Systems') $tool.user $tool.password '' ''
      if ($probe.code -eq 401 -and $tool.user) {{
        $lbody = @{{ UserName=$tool.user; Password=$tool.password }} | ConvertTo-Json -Compress
        $sr = Invoke-RfHttp 'POST' ($base + '/redfish/v1/SessionService/Sessions') '' '' '' $lbody
        if ($sr.code -in @(200, 201)) {{
          if ($sr.headers -match '(?im)^x-auth-token:\\s*(.+)$') {{ $token = $Matches[1].Trim() }}
          if ($sr.headers -match '(?im)^location:\\s*(.+)$') {{ $sessUri = $Matches[1].Trim() }}
        }} else {{
          $connErr = "Redfish 认证失败 (HTTP $($sr.code))"
        }}
      }} elseif ($probe.code -eq 0 -or ($probe.code -ge 400 -and $probe.code -ne 404)) {{
        $connErr = "Redfish 连接失败 (HTTP $($probe.code))"
      }}

      if (-not $connErr) {{
        $sysId = '1'; $chId = '1'; $mgrId = '1'
        try {{
          $r = Invoke-RfHttp 'GET' ($base + '/redfish/v1/Systems') $tool.user $tool.password $token ''
          if ($r.code -eq 200) {{ $o = $r.body | ConvertFrom-Json; if ($o.Members -and $o.Members[0].'@odata.id') {{ $sysId = ($o.Members[0].'@odata.id'.TrimEnd('/') -split '/')[-1] }} }}
          $r = Invoke-RfHttp 'GET' ($base + '/redfish/v1/Chassis') $tool.user $tool.password $token ''
          if ($r.code -eq 200) {{ $o = $r.body | ConvertFrom-Json; if ($o.Members -and $o.Members[0].'@odata.id') {{ $chId = ($o.Members[0].'@odata.id'.TrimEnd('/') -split '/')[-1] }} }}
          $r = Invoke-RfHttp 'GET' ($base + '/redfish/v1/Managers') $tool.user $tool.password $token ''
          if ($r.code -eq 200) {{ $o = $r.body | ConvertFrom-Json; if ($o.Members -and $o.Members[0].'@odata.id') {{ $mgrId = ($o.Members[0].'@odata.id'.TrimEnd('/') -split '/')[-1] }} }}
        }} catch {{}}

        foreach ($cmd in $tool.commands) {{
          $sw = [Diagnostics.Stopwatch]::StartNew()
          $uri = ($cmd.command -replace '^(?i)GET\\s+', '').Replace('{{system_id}}',$sysId).Replace('{{chassis_id}}',$chId).Replace('{{manager_id}}',$mgrId)
          $rr = if ($uri -match '\\*') {{ Invoke-RfWildcard $base $uri $tool.user $tool.password $token }} else {{ Invoke-RfSmartGet $base $uri $tool.user $tool.password $token }}
          if ($rr.ok -and $cmd.expand -and $rr.obj.Members) {{
            $expItems = @()
            foreach ($m in ($rr.obj.Members | Select-Object -First $cmd.max_members)) {{
              $oid = [string]$m.'@odata.id'
              if ($oid) {{
                $er = Invoke-RfHttp 'GET' ($base + $oid) $tool.user $tool.password $token ''
                if ($er.code -ge 200 -and $er.code -lt 300) {{ try {{ $expItems += ($er.body | ConvertFrom-Json) }} catch {{}} }}
              }}
            }}
            $rr.obj = [PSCustomObject]@{{ '@odata.id'=$rr.uri; MembersCount=$rr.obj.Members.Count; ExpandedMembers=$expItems }}
            $rr.raw = ($rr.obj | ConvertTo-Json -Depth 12)
          }}
          $sw.Stop()
          if ($rr.ok) {{
            $outTxt = Hide-Secret ($rr.raw) $tool.password
            $txtLines += "--- [OK] $($cmd.name) | $($cmd.command) ($($sw.ElapsedMilliseconds)ms) ---"
            $txtLines += $outTxt
            $txtLines += ""
            $cmdResults += [PSCustomObject]@{{ command_id=$cmd.id; name=$cmd.name; category=$cmd.category; command=$cmd.command; protocol='redfish'; ok=$true; output=$outTxt; error=''; duration_ms=$sw.ElapsedMilliseconds; structured=$rr.obj; unsupported=$false }}
            $totOk++
          }} else {{
            $tag = if ($rr.unsupported) {{ 'N/A' }} else {{ 'ERROR' }}
            $txtLines += "--- [$tag] $($cmd.name) | $($cmd.command) ($($rr.err)) ---"
            $txtLines += ""
            $cmdResults += [PSCustomObject]@{{ command_id=$cmd.id; name=$cmd.name; category=$cmd.category; command=$cmd.command; protocol='redfish'; ok=$false; output=''; error=Hide-Secret $rr.err $tool.password; duration_ms=$sw.ElapsedMilliseconds; structured=$null; unsupported=[bool]$rr.unsupported }}
            if ($rr.unsupported) {{ $totNa++ }} else {{ $totErr++ }}
          }}
        }}
        if ($token -and $sessUri) {{
          $delUrl = if ($sessUri -like 'http*') {{ $sessUri }} else {{ $base + $sessUri }}
          Invoke-RfHttp 'DELETE' $delUrl '' '' $token '' | Out-Null
        }}
      }} else {{
        $txtLines += "[连接失败] $(Hide-Secret $connErr $tool.password)"
        $txtLines += ""
      }}
    }} elseif ($proto -eq 'ipmi') {{
      if (-not $IpmiExe) {{
        $connErr = '未检测到 ipmitool.exe（可用 run_windows.bat 内置 pyghmi）'
        $txtLines += "[跳过] $connErr"; $txtLines += ""
      }} else {{
        foreach ($cmd in $tool.commands) {{
          $sw = [Diagnostics.Stopwatch]::StartNew()
          $env:IPMI_PASSWORD = $tool.password
          $ipmiArgs = @('-I','lanplus','-H',$tool.host,'-p',"$($tool.port)",'-U',$tool.user,'-E') + ($cmd.command -split '\\s+')
          $out = (& $IpmiExe @ipmiArgs 2>&1 | Out-String).Trim()
          $ok = ($LASTEXITCODE -eq 0)
          Remove-Item Env:IPMI_PASSWORD -ErrorAction SilentlyContinue
          $sw.Stop()
          $safeOut = Hide-Secret $out $tool.password
          $txtLines += "--- [$(if ($ok){{'OK'}}else{{'ERROR'}})] $($cmd.name) | $($cmd.command) ($($sw.ElapsedMilliseconds)ms) ---"
          $txtLines += $safeOut; $txtLines += ""
          $cmdResults += [PSCustomObject]@{{ command_id=$cmd.id; name=$cmd.name; category=$cmd.category; command=$cmd.command; protocol='ipmi'; ok=$ok; output=$(if($ok){{$safeOut}}else{{''}}); error=$(if($ok){{''}}else{{$safeOut}}); duration_ms=$sw.ElapsedMilliseconds; structured=$null; unsupported=$false }}
          if ($ok) {{ $totOk++ }} else {{ $totErr++ }}
        }}
      }}
    }} elseif ($proto -eq 'ssh') {{
      if (-not $PlinkExe) {{
        $connErr = '未检测到 plink.exe（可用 run_windows.bat 内置 paramiko 执行 SSH）'
        $txtLines += "[跳过] $connErr"; $txtLines += ""
      }} else {{
        $batch = @($tool.init) + @($tool.commands | ForEach-Object {{ $_.command }}) + @('quit','exit')
        $batchFile = [IO.Path]::GetTempFileName()
        [IO.File]::WriteAllText($batchFile, ($batch -join "`n") + "`n", (New-Object Text.UTF8Encoding($false)))
        $sw = [Diagnostics.Stopwatch]::StartNew()
        $out = (cmd /c "`"$PlinkExe`" -ssh -batch -P $($tool.port) -l `"$($tool.user)`" -pw `"$($tool.password)`" `"$($tool.host)`" < `"$batchFile`" 2>&1" | Out-String).Trim()
        $ok = ($LASTEXITCODE -eq 0 -or $out.Length -gt 20)
        $sw.Stop()
        Remove-Item $batchFile -Force -ErrorAction SilentlyContinue
        $safeOut = Hide-Secret $out $tool.password
        $txtLines += "--- [$(if($ok){{'OK'}}else{{'ERROR'}})] SSH 批量输出 ($($sw.ElapsedMilliseconds)ms) ---"
        $txtLines += $safeOut; $txtLines += ""
        $cmdResults += [PSCustomObject]@{{ command_id='ssh_batch'; name='SSH 批量巡检输出'; category='general'; command='ssh_batch'; protocol='ssh'; ok=$ok; output=$(if($ok){{$safeOut}}else{{''}}); error=$(if($ok){{''}}else{{$safeOut}}); duration_ms=$sw.ElapsedMilliseconds; structured=$null; unsupported=$false }}
        if ($ok) {{ $totOk++ }} else {{ $totErr++ }}
      }}
    }}

    $toolRuns += [PSCustomObject]@{{
      tool_id=$tool.tool_id; tool_name=$tool.tool_name; protocol=$proto; connection_error=Hide-Secret $connErr $tool.password;
      commands=$cmdResults; ok_count=($cmdResults | Where-Object {{ $_.ok }}).Count; fail_count=($cmdResults | Where-Object {{ -not $_.ok -and -not $_.unsupported }}).Count;
      unsupported_count=($cmdResults | Where-Object {{ -not $_.ok -and $_.unsupported }}).Count
    }}
  }}

  $status = if ($totOk -gt 0) {{ 'success' }} else {{ 'failed' }}
  if ($status -eq 'success') {{ $CntOk++; Write-Host "    -> 成功 (采集 $totOk 项)" }} else {{ $CntFail++; Write-Host "    -> 失败" }}
  [IO.File]::WriteAllText($txtPath, ($txtLines -join "`r`n"), (New-Object Text.UTF8Encoding($false)))
  $rec = [PSCustomObject]@{{
    device_id=$dev.id; device_name=$dev.name; ip=$dev.ip; bmc_ip=$dev.bmc_ip; device_type=$dev.device_type; vendor=$dev.vendor;
    inspected_at=$StartedAt; status=$status; commands_ok=$totOk; commands_failed=$totErr; commands_unsupported=$totNa;
    tool_runs=$toolRuns; raw_txt_file=($dev.slug+'.txt'); raw_json_file=($dev.slug+'.json')
  }}
  [IO.File]::WriteAllText($jsonPath, ($rec | ConvertTo-Json -Depth 15), (New-Object Text.UTF8Encoding($false)))
  $ManifestDevs += [PSCustomObject]@{{ device_id=$dev.id; device_name=$dev.name; ip=$devAddr; status=$status; commands_ok=$totOk }}
}}

$FinishedAt = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
$manifest = [PSCustomObject]@{{
  job_id="ps_$TsTag"; source='portable_inspector'; portable_bundle=$true; customer_name=$CustomerName;
  date_str=$DateStr; time_str=$TimeStr; started_at=$StartedAt; finished_at=$FinishedAt;
  total=$Targets.Count; succeeded=$CntOk; partial=0; failed=$CntFail; skipped=$CntSkip; devices=$ManifestDevs
}}
[IO.File]::WriteAllText((Join-Path $RunDir 'manifest.json'), ($manifest | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding($false)))

$sumLines = @(
  "客户名称: $CustomerName",
  "巡检时间: $StartedAt ~ $FinishedAt",
  "统计结果: 共 $($Targets.Count) 台 | 成功 $CntOk | 失败 $CntFail | 跳过 $CntSkip"
)
[IO.File]::WriteAllText((Join-Path $RunDir 'summary.txt'), ($sumLines -join "`r`n"), (New-Object Text.UTF8Encoding($false)))

$ZipPath = Join-Path $OutputRoot ("$ArchivePrefix" + "_巡检日志_" + $TsTag + ".zip")
Compress-Archive -Path $RunDir -DestinationPath $ZipPath -Force
Write-Host ""
Write-Host "================================================================"
Write-Host "巡检完成：成功 $CntOk | 失败 $CntFail | 跳过 $CntSkip"
Write-Host "打包完成：$ZipPath"
Write-Host "请将该 .zip 文件带回并导入 InspectTool ->「诊断日志与导入」生成 Word 报告。"
Write-Host "================================================================"
"""
    # UTF-8 with BOM for Windows PowerShell 5.1 Chinese compatibility
    return ("\ufeff" + script.replace("\r\n", "\n").replace("\n", "\r\n")).encode("utf-8")
