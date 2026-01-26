#!/usr/bin/env python3
"""freshrss-tool

Tiny CLI for FreshRSS via the Google Reader compatible API.

Design goals:
- No secrets on disk / in repo
- Pull credentials from 1Password at runtime (via `op read`)
- Zero non-stdlib dependencies

Requires: Python 3.9+
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import textwrap
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple, Union


DEFAULT_USER_REF = "op://Aperim/FreshRSS | ProdCity | Troy/username"
DEFAULT_PASS_REF = "op://Aperim/FreshRSS | ProdCity | Troy/api password"


class HttpError(RuntimeError):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} for {url}\n{body}")
        self.status = status
        self.body = body
        self.url = url


def op_read(ref: str) -> str:
    """Read a secret field from 1Password via `op read <ref>`."""
    try:
        out = subprocess.check_output(["op", "read", ref], text=True)
        return out.strip()
    except subprocess.CalledProcessError as e:
        raise RuntimeError(
            f"Failed to read 1Password ref via op: {ref}\n"
            f"Ensure OP_SERVICE_ACCOUNT_TOKEN is set and the ref is correct.\n"
            f"Underlying error: {e}"
        )


def freshrss_api_base() -> str:
    base_url = os.environ.get("FRESHRSS_BASE_URL")
    if not base_url:
        raise RuntimeError(
            "FRESHRSS_BASE_URL is required (e.g. https://freshrss.production.city)"
        )
    return base_url.rstrip("/") + "/api/greader.php"


def _http(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, Any]] = None,
    form: Optional[Union[Dict[str, Any], List[Tuple[str, Any]]]] = None,
    timeout: int = 30,
) -> Tuple[int, Dict[str, str], bytes]:
    if params:
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        url = url + ("&" if "?" in url else "?") + qs

    data: Optional[bytes] = None
    req_headers = {"User-Agent": "freshrss-tool/0.1"}
    if headers:
        req_headers.update(headers)

    if form is not None:
        if isinstance(form, dict):
            form_items = list(form.items())
        else:
            form_items = form
        encoded = urllib.parse.urlencode(form_items, doseq=True).encode("utf-8")
        data = encoded
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    req = urllib.request.Request(url, data=data, method=method.upper(), headers=req_headers)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read()
            return status, hdrs, body
    except urllib.error.HTTPError as e:  # type: ignore
        body = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else ""
        raise HttpError(e.code, body, url)


def _maybe_json(body: bytes, content_type: str) -> Any:
    text = body.decode("utf-8", errors="replace")
    if "json" in (content_type or ""):
        try:
            return json.loads(text)
        except Exception:
            return text
    return text


def clientlogin(user: str, passwd: str) -> str:
    """Get GoogleLogin auth token from ClientLogin."""
    url = freshrss_api_base() + "/accounts/ClientLogin"
    status, hdrs, body = _http("POST", url, form={"Email": user, "Passwd": passwd})
    if status >= 400:
        raise HttpError(status, body.decode("utf-8", errors="replace"), url)

    text = body.decode("utf-8", errors="replace")
    auth = None
    for line in text.splitlines():
        if line.startswith("Auth="):
            auth = line.split("=", 1)[1].strip()
            break
    if not auth:
        raise RuntimeError("ClientLogin succeeded but no Auth token found. Response:\n" + text)
    return auth


def authed_get(path: str, auth: str, params: Optional[Dict[str, Any]] = None) -> Any:
    url = freshrss_api_base() + path
    headers = {"Authorization": f"GoogleLogin auth={auth}"}
    status, hdrs, body = _http("GET", url, headers=headers, params=params)
    return _maybe_json(body, hdrs.get("content-type", ""))


def authed_post(
    path: str,
    auth: str,
    data: Union[Dict[str, Any], List[Tuple[str, Any]]],
    write_token: Optional[str] = None,
) -> Any:
    url = freshrss_api_base() + path
    headers = {"Authorization": f"GoogleLogin auth={auth}"}

    if write_token is not None:
        if isinstance(data, dict):
            data = {**data, "T": write_token}
        else:
            data = list(data) + [("T", write_token)]

    status, hdrs, body = _http("POST", url, headers=headers, form=data)
    return _maybe_json(body, hdrs.get("content-type", ""))


def get_write_token(auth: str) -> str:
    tok = authed_get("/reader/api/0/token", auth=auth)
    if not isinstance(tok, str):
        raise RuntimeError(f"Unexpected token response: {tok!r}")
    return tok.strip()


def iso(ts: Optional[int]) -> str:
    if not ts:
        return ""
    try:
        return dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).isoformat()
    except Exception:
        return str(ts)


def pretty_items(items: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for it in items:
        title = (it.get("title") or "").strip()
        url = ""
        for alt in it.get("alternate") or []:
            if isinstance(alt, dict) and alt.get("href"):
                url = alt["href"]
                break
        published = iso(it.get("published"))
        lines.append(f"- {title}\n  {url}\n  {published}")
    return "\n".join(lines)


def _auth_from_op() -> str:
    user_ref = os.environ.get("FRESHRSS_USER_REF", DEFAULT_USER_REF)
    pass_ref = os.environ.get("FRESHRSS_PASS_REF", DEFAULT_PASS_REF)
    user = op_read(user_ref)
    passwd = op_read(pass_ref)
    return clientlogin(user, passwd)


def cmd_counts(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    data = authed_get("/reader/api/0/unread-count", auth, params={"output": "json"})
    print(json.dumps(data, indent=2, sort_keys=True))


def cmd_unread(args: argparse.Namespace) -> None:
    auth = _auth_from_op()

    params: Dict[str, Any] = {
        "output": "json",
        "n": args.n,
        # Exclude read items.
        "xt": "user/-/state/com.google/read",
    }
    data = authed_get("/reader/api/0/stream/contents/reading-list", auth, params=params)

    if args.pretty and isinstance(data, dict) and isinstance(data.get("items"), list):
        print(pretty_items(data["items"]))
    else:
        print(json.dumps(data, indent=2, sort_keys=True) if not isinstance(data, str) else data)


def cmd_mark_read(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    write_token = get_write_token(auth)

    # Mark items as read via edit-tag endpoint.
    form: List[Tuple[str, Any]] = [
        ("ac", "edit-tags"),
        ("a", "user/-/state/com.google/read"),
    ]
    for item_id in args.id:
        form.append(("i", item_id))

    resp = authed_post("/reader/api/0/edit-tag", auth, data=form, write_token=write_token)
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="freshrss.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=textwrap.dedent(
            """
            FreshRSS CLI via Google Reader API.

            Requires:
              - FRESHRSS_BASE_URL
              - OP_SERVICE_ACCOUNT_TOKEN (for op CLI)

            Optional:
              - FRESHRSS_USER_REF / FRESHRSS_PASS_REF (1Password refs)
            """
        ).strip(),
    )

    sub = p.add_subparsers(dest="cmd", required=True)

    c_counts = sub.add_parser("counts", help="Show unread counts")
    c_counts.set_defaults(func=cmd_counts)

    c_unread = sub.add_parser("unread", help="List unread items")
    c_unread.add_argument("--n", type=int, default=20, help="Number of items")
    c_unread.add_argument("--pretty", action="store_true", help="Human-friendly output")
    c_unread.set_defaults(func=cmd_unread)

    c_mark = sub.add_parser("mark-read", help="Mark items read")
    c_mark.add_argument("--id", action="append", required=True, help="Item id (repeatable)")
    c_mark.set_defaults(func=cmd_mark_read)

    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
