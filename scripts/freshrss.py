#!/usr/bin/env python3
"""freshrss-tool

Tiny CLI for FreshRSS via the Google Reader compatible API.

Design goals:
- No secrets in repo
- Pull credentials from 1Password at runtime (via `op read`)
- Zero non-stdlib dependencies

Requires: Python 3.9+

Notes on auth caching:
- FreshRSS ClientLogin returns an auth token.
- You *can* cache it on disk to avoid re-authing for every command, but it is
  effectively a bearer secret.
- This tool keeps caching OFF by default.
- Enable short-lived caching with FRESHRSS_AUTH_CACHE_SECONDS.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import stat
import subprocess
import sys
import textwrap
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple, Union


# Defaults are set to Troy's 1Password item UUID because the title contains a '|'
# which 1Password secret references do not accept.
# Override via FRESHRSS_USER_REF / FRESHRSS_PASS_REF if you store credentials elsewhere.
DEFAULT_USER_REF = "op://Aperim/zrde4yjlfgywc2q6yaoq33doa4/username"
# "api password" field id from the same item
DEFAULT_PASS_REF = "op://Aperim/zrde4yjlfgywc2q6yaoq33doa4/uembtwffq4smphok6d4vr5h2pi"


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


def _cache_dir() -> str:
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return xdg
    return os.path.join(os.path.expanduser("~"), ".cache")


def _auth_cache_path() -> str:
    return os.path.join(_cache_dir(), "freshrss-tool", "auth.json")


def _load_cached_auth() -> Optional[str]:
    cache_seconds = int(os.environ.get("FRESHRSS_AUTH_CACHE_SECONDS", "0") or "0")
    if cache_seconds <= 0:
        return None

    path = _auth_cache_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        auth = data.get("auth")
        exp = int(data.get("expires_at", 0) or 0)
        if not auth:
            return None
        if time.time() >= exp:
            return None
        return str(auth)
    except FileNotFoundError:
        return None
    except Exception:
        # Cache corruption should not break the tool.
        return None


def _save_cached_auth(auth: str) -> None:
    cache_seconds = int(os.environ.get("FRESHRSS_AUTH_CACHE_SECONDS", "0") or "0")
    if cache_seconds <= 0:
        return

    path = _auth_cache_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)

    tmp = path + ".tmp"
    payload = {
        "auth": auth,
        "expires_at": int(time.time()) + cache_seconds,
    }

    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)

    # Restrict permissions: 0600
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp, path)


def _http(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, Any]] = None,
    form: Optional[Union[Dict[str, Any], List[Tuple[str, Any]]]] = None,
    timeout: int = 30,
) -> Tuple[int, Dict[str, str], bytes]:
    if params:
        qs = urllib.parse.urlencode(
            {k: v for k, v in params.items() if v is not None}, doseq=True
        )
        url = url + ("&" if "?" in url else "?") + qs

    data: Optional[bytes] = None
    req_headers = {"User-Agent": "freshrss-tool/0.2"}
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
    status, _hdrs, body = _http("POST", url, form={"Email": user, "Passwd": passwd})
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
    _status, hdrs, body = _http("GET", url, headers=headers, params=params)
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

    _status, hdrs, body = _http("POST", url, headers=headers, form=data)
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


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: List[str] = []

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)


def _html_to_text(s: str) -> str:
    # Basic HTML -> text for chat/digest use.
    s = s or ""
    parser = _TextExtractor()
    try:
        parser.feed(s)
    except Exception:
        # fall back to naive stripping
        return re.sub(r"<[^>]+>", " ", s)
    text = " ".join(parser.parts)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _item_link(item: Dict[str, Any]) -> str:
    for alt in item.get("alternate") or []:
        if isinstance(alt, dict) and alt.get("href"):
            return str(alt["href"])
    return ""


def _item_source_title(item: Dict[str, Any]) -> str:
    origin = item.get("origin")
    if isinstance(origin, dict):
        return str(origin.get("title") or "").strip()
    return ""


def _item_domain(item: Dict[str, Any]) -> str:
    url = _item_link(item)
    if not url:
        return ""
    try:
        host = urllib.parse.urlparse(url).netloc
        return host
    except Exception:
        return ""


def _item_content_html(item: Dict[str, Any]) -> str:
    # Prefer full content; fall back to summary.
    content = item.get("content")
    if isinstance(content, dict) and isinstance(content.get("content"), str):
        return content["content"]
    summary = item.get("summary")
    if isinstance(summary, dict) and isinstance(summary.get("content"), str):
        return summary["content"]
    return ""


def pretty_items(items: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for it in items:
        title = (it.get("title") or "").strip()
        url = _item_link(it)
        published = iso(it.get("published"))
        lines.append(f"- {title}\n  {url}\n  {published}")
    return "\n".join(lines)


def _truncate(s: str, n: int) -> str:
    s = (s or "").strip()
    if n <= 0 or len(s) <= n:
        return s
    return s[: max(0, n - 1)].rstrip() + "…"


def fetch_unread(auth: str, n: int) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "output": "json",
        "n": n,
        # Exclude read items.
        "xt": "user/-/state/com.google/read",
    }
    data = authed_get("/reader/api/0/stream/contents/reading-list", auth, params=params)
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected unread response: {data!r}")
    return data


def fetch_starred(auth: str, n: int) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "output": "json",
        "n": n,
    }
    data = authed_get("/reader/api/0/stream/contents/starred", auth, params=params)
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected starred response: {data!r}")
    return data


def _auth_from_op() -> str:
    cached = _load_cached_auth()
    if cached:
        return cached

    user_ref = os.environ.get("FRESHRSS_USER_REF", DEFAULT_USER_REF)
    pass_ref = os.environ.get("FRESHRSS_PASS_REF", DEFAULT_PASS_REF)
    user = op_read(user_ref)
    passwd = op_read(pass_ref)
    auth = clientlogin(user, passwd)
    _save_cached_auth(auth)
    return auth


def cmd_counts(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    data = authed_get("/reader/api/0/unread-count", auth, params={"output": "json"})
    print(json.dumps(data, indent=2, sort_keys=True))


# -----------------
# Feed management
# -----------------

def fetch_subscriptions(auth: str) -> Dict[str, Any]:
    """List subscriptions (feeds) configured in FreshRSS."""
    data = authed_get("/reader/api/0/subscription/list", auth, params={"output": "json"})
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected subscription list response: {data!r}")
    return data


def _feed_stream_id(feed_url: str) -> str:
    """Build a stream id for a feed URL.

    Google Reader-style APIs typically use: s=feed/<urlencoded feed url>
    """
    feed_url = (feed_url or "").strip()
    return "feed/" + urllib.parse.quote(feed_url, safe="")


def edit_subscription(
    auth: str,
    action: str,
    feed_url: str,
    title: Optional[str] = None,
    labels: Optional[List[str]] = None,
) -> Any:
    """Subscribe/unsubscribe or edit a feed subscription.

    FreshRSS implements the Google Reader compatible API, but behaviour can vary.

    For subscribe, we prefer `/subscription/quickadd` because it is broadly
    compatible across implementations. If title/labels are provided, we follow
    up with an `edit` call to set metadata.

    Endpoints:
      - POST /reader/api/0/subscription/quickadd   (quickadd=<feed_url>)
      - POST /reader/api/0/subscription/edit       (ac=unsubscribe|edit, s=<stream id>)

    Note: server behaviour varies across Google Reader compatible implementations.
    """
    write_token = get_write_token(auth)

    stream_id = _feed_stream_id(feed_url)

    if action == "subscribe":
        # 1) Subscribe (broad compatibility)
        resp = authed_post(
            "/reader/api/0/subscription/quickadd",
            auth,
            data=[("quickadd", (feed_url or "").strip())],
            write_token=write_token,
        )

        # 2) Optionally set metadata (title/labels)
        if title or (labels and len(labels) > 0):
            form: List[Tuple[str, Any]] = [("ac", "edit"), ("s", stream_id)]
            if title:
                form.append(("t", title))
            for lab in labels or []:
                lab = (lab or "").strip()
                if not lab:
                    continue
                form.append(("a", f"user/-/label/{lab}"))
            try:
                authed_post(
                    "/reader/api/0/subscription/edit",
                    auth,
                    data=form,
                    write_token=write_token,
                )
            except HttpError:
                # Some FreshRSS deployments reject edit-tagging a subscription
                # (e.g. label/title updates) even though quickadd succeeded.
                # Subscribe is the primary goal; treat metadata as best-effort.
                pass
        return resp

    # unsubscribe/edit
    form2: List[Tuple[str, Any]] = [("ac", action), ("s", stream_id)]
    if title:
        form2.append(("t", title))
    for lab in labels or []:
        lab = (lab or "").strip()
        if not lab:
            continue
        form2.append(("a", f"user/-/label/{lab}"))

    return authed_post(
        "/reader/api/0/subscription/edit",
        auth,
        data=form2,
        write_token=write_token,
    )


def _pretty_subscriptions(data: Dict[str, Any]) -> str:
    subs = data.get("subscriptions")
    if not isinstance(subs, list):
        return json.dumps(data, indent=2, sort_keys=True)

    lines: List[str] = []
    for s in subs:
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "").strip()
        feed_id = str(s.get("id") or "")
        url = str(s.get("htmlUrl") or "")
        cats = []
        for c in s.get("categories") or []:
            if isinstance(c, dict) and c.get("label"):
                cats.append(str(c.get("label")))
        cats_s = ", ".join(cats)
        meta = " · ".join([x for x in [feed_id, cats_s] if x])
        if meta:
            lines.append(f"- {title}\n  {url}\n  {meta}")
        else:
            lines.append(f"- {title}\n  {url}")
    return "\n".join(lines)


def _check_url_reachable(url: str, timeout: int = 10) -> Tuple[bool, Optional[str]]:
    """Best-effort reachability check for a feed URL.

    Returns (ok, hint). hint is used to suggest a possible fix.

    This does not require FreshRSS auth; it checks the feed origin URL directly.
    """
    url = (url or "").strip()
    if not url:
        return False, "empty url"

    # Try the provided URL.
    try:
        _http("GET", url, timeout=timeout)
        return True, None
    except Exception:
        pass

    # Heuristic: try http -> https upgrade.
    if url.startswith("http://"):
        https = "https://" + url[len("http://") :]
        try:
            _http("GET", https, timeout=timeout)
            return False, f"reachable over https: {https}"
        except Exception:
            return False, "unreachable"

    return False, "unreachable"


def cmd_feeds_list(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    data = fetch_subscriptions(auth)
    if args.pretty:
        print(_pretty_subscriptions(data))
    else:
        print(json.dumps(data, indent=2, sort_keys=True))


def cmd_feeds_add(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_subscription(auth, action="subscribe", feed_url=args.url, title=args.title, labels=args.label)
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def cmd_feeds_remove(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_subscription(auth, action="unsubscribe", feed_url=args.url)
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def cmd_feeds_check(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    data = fetch_subscriptions(auth)
    subs = data.get("subscriptions")
    if not isinstance(subs, list):
        raise RuntimeError("Unexpected subscription list format")

    results: List[Dict[str, Any]] = []

    for s in subs:
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "").strip()
        url = str(s.get("htmlUrl") or "").strip()
        ok, hint = _check_url_reachable(url, timeout=int(args.timeout))
        entry: Dict[str, Any] = {"title": title, "url": url, "ok": ok}
        if hint:
            entry["hint"] = hint
        results.append(entry)

        if (not ok) and hint and hint.startswith("reachable over https:") and args.apply:
            https = hint.split(":", 1)[1].strip()
            # Replace subscription by unsubscribing old and subscribing new.
            # This is a best-effort repair; server behavior may vary.
            edit_subscription(auth, action="unsubscribe", feed_url=url)
            edit_subscription(auth, action="subscribe", feed_url=https)

    if args.pretty:
        for r in results:
            status = "OK" if r.get("ok") else "FAIL"
            line = f"- [{status}] {r.get('title') or ''}\n  {r.get('url') or ''}"
            if r.get("hint"):
                line += f"\n  {r['hint']}"
            print(line)
    else:
        print(json.dumps({"items": results}, indent=2, sort_keys=True))


def cmd_unread(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    data = fetch_unread(auth, args.n)

    if args.pretty and isinstance(data.get("items"), list):
        print(pretty_items(data["items"]))
    else:
        print(json.dumps(data, indent=2, sort_keys=True))


def cmd_digest(args: argparse.Namespace) -> None:
    """A chat-friendly digest list for unread items."""
    auth = _auth_from_op()
    data = fetch_unread(auth, args.n)
    items = data.get("items")
    if not isinstance(items, list):
        print(json.dumps(data, indent=2, sort_keys=True))
        return

    lines: List[str] = []
    for idx, it in enumerate(items, start=1):
        title = (it.get("title") or "").strip()
        url = _item_link(it)
        domain = _item_domain(it)
        source = _item_source_title(it)
        published = iso(it.get("published"))

        snippet = ""
        if args.snippet_chars and int(args.snippet_chars) > 0:
            html_body = _item_content_html(it)
            snippet = _truncate(_html_to_text(html_body), int(args.snippet_chars))

        meta_bits = [b for b in [domain or source, published] if b]
        meta = " · ".join(meta_bits)
        if meta:
            lines.append(f"{idx}. {title}\n   {url}\n   {meta}")
        else:
            lines.append(f"{idx}. {title}\n   {url}")
        if snippet:
            lines.append(f"   {snippet}")

    print("\n".join(lines))


def cmd_article(args: argparse.Namespace) -> None:
    """Print the cached article body (from content/summary) for a given item id or index."""
    auth = _auth_from_op()
    data = fetch_unread(auth, args.n)
    items = data.get("items")
    if not isinstance(items, list):
        raise RuntimeError("Could not load items")

    item = None

    if args.index is not None:
        idx = int(args.index)
        if idx < 1 or idx > len(items):
            raise RuntimeError(f"Index out of range: {idx} (1..{len(items)})")
        item = items[idx - 1]
    else:
        target_id = args.id
        if not target_id:
            raise RuntimeError("Provide --id or --index")
        for it in items:
            if str(it.get("id")) == target_id:
                item = it
                break

    if item is None:
        raise RuntimeError(
            "Item not found in the current unread batch. "
            "Re-run with a larger --n, or use --index from the current triage/digest."
        )

    title = (item.get("title") or "").strip()
    url = _item_link(item)
    published = iso(item.get("published"))
    html_body = _item_content_html(item)

    if args.json:
        print(json.dumps(item, indent=2, sort_keys=True))
        return

    print(title)
    if url:
        print(url)
    if published:
        print(published)
    print("")

    if not html_body:
        print("(No cached article body in feed; falling back to original URL.)")
        return

    if args.html:
        print(html_body)
    else:
        print(_html_to_text(html_body))


def edit_tags(
    auth: str,
    item_ids: List[str],
    add: Optional[List[str]] = None,
    remove: Optional[List[str]] = None,
    annotation: Optional[str] = None,
) -> Any:
    """Edit tags on one or more items.

    Google Reader API conventions:
      - a=... adds a tag
      - r=... removes a tag (e.g. remove read => mark unread)

    Sharing:
      - Add user/-/state/com.google/broadcast to share
      - Some implementations accept `annotation` for "share with note"
    """
    write_token = get_write_token(auth)
    form: List[Tuple[str, Any]] = [("ac", "edit-tags")]
    for t in add or []:
        form.append(("a", t))
    for t in remove or []:
        form.append(("r", t))
    if annotation:
        form.append(("annotation", annotation))
    for item_id in item_ids:
        form.append(("i", item_id))

    return authed_post("/reader/api/0/edit-tag", auth, data=form, write_token=write_token)


def cmd_mark_read(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_tags(
        auth,
        item_ids=[str(x) for x in args.id],
        add=["user/-/state/com.google/read"],
    )
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def cmd_mark_unread(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_tags(
        auth,
        item_ids=[str(x) for x in args.id],
        remove=["user/-/state/com.google/read"],
    )
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def cmd_star(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_tags(
        auth,
        item_ids=[str(x) for x in args.id],
        add=["user/-/state/com.google/starred"],
    )
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def cmd_unstar(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_tags(
        auth,
        item_ids=[str(x) for x in args.id],
        remove=["user/-/state/com.google/starred"],
    )
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def cmd_share(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_tags(
        auth,
        item_ids=[str(x) for x in args.id],
        add=["user/-/state/com.google/broadcast"],
        annotation=args.annotation,
    )
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def cmd_unshare(args: argparse.Namespace) -> None:
    auth = _auth_from_op()
    resp = edit_tags(
        auth,
        item_ids=[str(x) for x in args.id],
        remove=["user/-/state/com.google/broadcast"],
    )
    print(json.dumps(resp, indent=2, sort_keys=True) if not isinstance(resp, str) else resp)


def _parse_indices(values: List[str]) -> List[int]:
    out: List[int] = []
    for v in values:
        for part in v.split(","):
            part = part.strip()
            if not part:
                continue
            out.append(int(part))
    return out


def _indices_to_ids(items: List[Dict[str, Any]], indices: List[int]) -> List[str]:
    chosen: List[str] = []
    for i in indices:
        if i < 1 or i > len(items):
            raise RuntimeError(f"Index out of range: {i} (1..{len(items)})")
        item_id = items[i - 1].get("id")
        if item_id:
            chosen.append(str(item_id))
    return chosen


def cmd_triage(args: argparse.Namespace) -> None:
    auth = _auth_from_op()

    if args.starred:
        data = fetch_starred(auth, args.n)
    else:
        data = fetch_unread(auth, args.n)

    items = data.get("items")
    if not isinstance(items, list):
        print(json.dumps(data, indent=2, sort_keys=True))
        return

    # Print triage list.
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return

    lines: List[str] = []
    for idx, it in enumerate(items, start=1):
        item_id = it.get("id", "")
        title = (it.get("title") or "").strip()
        url = _item_link(it)
        published = iso(it.get("published"))

        lines.append(f"{idx:>2}. {title}\n    {url}\n    id={item_id}  {published}")

        if args.snippet_chars and int(args.snippet_chars) > 0:
            snippet = _truncate(_html_to_text(_item_content_html(it)), int(args.snippet_chars))
            if snippet:
                lines.append(f"    {snippet}")

    print("\n".join(lines))

    if args.print_ids:
        print("\n# ids")
        for it in items:
            if it.get("id"):
                print(it["id"])

    # Optional actions
    actions: List[
        Tuple[
            str,
            Optional[List[str]],
            Optional[List[str]],
            Optional[List[str]],
            Optional[str],
        ]
    ] = []
    # (label, indices_spec_list, add_tags, remove_tags, annotation)
    if args.mark_read:
        actions.append(("mark-read", args.mark_read, ["user/-/state/com.google/read"], None, None))
    if args.mark_unread:
        actions.append(("mark-unread", args.mark_unread, None, ["user/-/state/com.google/read"], None))
    if args.star:
        actions.append(("star", args.star, ["user/-/state/com.google/starred"], None, None))
    if args.unstar:
        actions.append(("unstar", args.unstar, None, ["user/-/state/com.google/starred"], None))
    if args.share:
        actions.append(("share", args.share, ["user/-/state/com.google/broadcast"], None, args.annotation))
    if args.unshare:
        actions.append(("unshare", args.unshare, None, ["user/-/state/com.google/broadcast"], None))

    for label, indices_spec, add_tags, remove_tags, annotation in actions:
        if not indices_spec:
            continue
        indices = _parse_indices(indices_spec)
        chosen = _indices_to_ids(items, indices)
        if not chosen:
            continue
        resp = edit_tags(auth, item_ids=chosen, add=add_tags, remove=remove_tags, annotation=annotation)
        if args.quiet:
            continue
        print(f"\n# {label} result")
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
              - FRESHRSS_AUTH_CACHE_SECONDS (enable short-lived on-disk auth token cache)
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

    c_digest = sub.add_parser("digest", help="Chat-friendly digest for unread items")
    c_digest.add_argument("--n", type=int, default=20, help="Number of items")
    c_digest.add_argument(
        "--snippet-chars",
        type=int,
        default=0,
        help="Include a short snippet (approx chars) from cached content/summary",
    )
    c_digest.set_defaults(func=cmd_digest)

    c_article = sub.add_parser(
        "article",
        help="Print cached article body (content/summary) for an item id",
    )
    g = c_article.add_mutually_exclusive_group(required=True)
    g.add_argument("--id", help="Item id (from triage/digest)")
    g.add_argument("--index", type=int, help="Item index from current unread batch (1-based)")
    c_article.add_argument("--n", type=int, default=50, help="Fetch this many unread items to search")
    c_article.add_argument("--html", action="store_true", help="Output HTML instead of text")
    c_article.add_argument("--json", action="store_true", help="Raw JSON for the item")
    c_article.set_defaults(func=cmd_article)

    c_mark = sub.add_parser("mark-read", help="Mark items read")
    c_mark.add_argument("--id", action="append", required=True, help="Item id (repeatable)")
    c_mark.set_defaults(func=cmd_mark_read)

    c_unread = sub.add_parser("mark-unread", help="Mark items unread")
    c_unread.add_argument("--id", action="append", required=True, help="Item id (repeatable)")
    c_unread.set_defaults(func=cmd_mark_unread)

    c_star = sub.add_parser("star", help="Star items")
    c_star.add_argument("--id", action="append", required=True, help="Item id (repeatable)")
    c_star.set_defaults(func=cmd_star)

    c_unstar = sub.add_parser("unstar", help="Unstar items")
    c_unstar.add_argument("--id", action="append", required=True, help="Item id (repeatable)")
    c_unstar.set_defaults(func=cmd_unstar)

    c_share = sub.add_parser("share", help="Share items (broadcast)")
    c_share.add_argument("--id", action="append", required=True, help="Item id (repeatable)")
    c_share.add_argument("--annotation", help="Optional share note (if supported)")
    c_share.set_defaults(func=cmd_share)

    c_unshare = sub.add_parser("unshare", help="Unshare items (remove broadcast)")
    c_unshare.add_argument("--id", action="append", required=True, help="Item id (repeatable)")
    c_unshare.set_defaults(func=cmd_unshare)

    c_triage = sub.add_parser(
        "triage",
        help="Show a numbered list of items (unread by default; optionally take actions by index)",
    )
    c_triage.add_argument("--n", type=int, default=30, help="Number of items")
    c_triage.add_argument("--json", action="store_true", help="Raw JSON output")
    c_triage.add_argument("--starred", action="store_true", help="Show starred items instead of unread")
    c_triage.add_argument(
        "--snippet-chars",
        type=int,
        default=0,
        help="Include a short snippet (approx chars) from cached content/summary",
    )
    c_triage.add_argument(
        "--mark-read",
        action="append",
        help="Mark item(s) read by index (e.g. --mark-read 1,2,5). Repeatable.",
    )
    c_triage.add_argument(
        "--mark-unread",
        action="append",
        help="Mark item(s) unread by index (e.g. --mark-unread 3,4). Repeatable.",
    )
    c_triage.add_argument(
        "--star",
        action="append",
        help="Star item(s) by index (e.g. --star 1,2). Repeatable.",
    )
    c_triage.add_argument(
        "--unstar",
        action="append",
        help="Unstar item(s) by index (e.g. --unstar 7). Repeatable.",
    )
    c_triage.add_argument(
        "--share",
        action="append",
        help="Share item(s) by index (broadcast) (e.g. --share 1,2). Repeatable.",
    )
    c_triage.add_argument(
        "--unshare",
        action="append",
        help="Unshare item(s) by index (remove broadcast) (e.g. --unshare 7). Repeatable.",
    )
    c_triage.add_argument(
        "--annotation",
        help="Optional note when sharing (applies to --share actions; if supported by server)",
    )
    c_triage.add_argument("--quiet", action="store_true", help="No result output")
    c_triage.add_argument("--print-ids", action="store_true", help="Also print the ids")
    c_triage.set_defaults(func=cmd_triage)

    # Feed management
    c_feeds = sub.add_parser("feeds", help="Manage feed subscriptions")
    feeds_sub = c_feeds.add_subparsers(dest="feeds_cmd", required=True)

    c_feeds_list = feeds_sub.add_parser("list", help="List configured feeds/subscriptions")
    c_feeds_list.add_argument("--pretty", action="store_true", help="Human-friendly output")
    c_feeds_list.set_defaults(func=cmd_feeds_list)

    c_feeds_add = feeds_sub.add_parser("add", help="Subscribe to a new feed")
    c_feeds_add.add_argument("--url", required=True, help="Feed URL")
    c_feeds_add.add_argument("--title", help="Optional title (if server supports)")
    c_feeds_add.add_argument(
        "--label",
        action="append",
        help="Optional label/category (repeatable). Example: --label News",
    )
    c_feeds_add.set_defaults(func=cmd_feeds_add)

    c_feeds_rm = feeds_sub.add_parser("remove", help="Unsubscribe from a feed")
    c_feeds_rm.add_argument("--url", required=True, help="Feed URL")
    c_feeds_rm.set_defaults(func=cmd_feeds_remove)

    c_feeds_check = feeds_sub.add_parser(
        "check",
        help="Check feed URLs for reachability; optionally attempt safe repairs",
    )
    c_feeds_check.add_argument("--timeout", type=int, default=10, help="Per-feed timeout (seconds)")
    c_feeds_check.add_argument("--pretty", action="store_true", help="Human-friendly output")
    c_feeds_check.add_argument(
        "--apply",
        action="store_true",
        help="Apply safe fixes where possible (currently: http→https replacement)",
    )
    c_feeds_check.set_defaults(func=cmd_feeds_check)

    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
