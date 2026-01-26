# freshrss-tool

CLI/tooling for **FreshRSS** (self-hosted RSS aggregator) using the **Google Reader compatible API**.

This repo is designed to support conversational workflows like:

- “what’s unread?”
- “show me the next 20 unread items”
- “mark these as read”

It follows the same hygiene as `tfnsw-tool`:

- **No secrets committed**
- Credentials pulled at runtime from **1Password**
- Output starts as **raw JSON** (with a `--pretty` mode for human-friendly output)

---

## API

FreshRSS supports a Google Reader compatible API at:

- `https://<your-freshrss>/api/greader.php`

Docs:
- https://freshrss.github.io/FreshRSS/en/developers/06_GoogleReader_API.html

Auth flow:
1. `accounts/ClientLogin` using username + API password → returns an `Auth=` token
2. For read-only calls: `Authorization: GoogleLogin auth=<Auth>`
3. For write calls: fetch a write token via `/reader/api/0/token` and include it in POSTs (as `T=<token>`)

Optional auth caching:
- Disabled by default (auth token is sensitive)
- Enable a short-lived on-disk cache:

```bash
export FRESHRSS_AUTH_CACHE_SECONDS=300  # 5 minutes
```

---

## Auth / secrets

This tool expects FreshRSS credentials in 1Password (no secrets stored in repo).

Defaults (as recorded in `TOOLS.md`):
- Vault: `Aperim`
- Item: `FreshRSS | ProdCity | Troy`
- Fields: `username` + `api password`

⚠️ 1Password secret references don’t allow some characters (notably `|`) in the *item title*.
So this tool defaults to using Troy’s **item UUID** instead of the title.

Override the 1Password references:

```bash
export FRESHRSS_USER_REF='op://Aperim/FreshRSS | ProdCity | Troy/username'
export FRESHRSS_PASS_REF='op://Aperim/FreshRSS | ProdCity | Troy/api password'
```

Select the FreshRSS base URL:

```bash
export FRESHRSS_BASE_URL='https://freshrss.production.city'
# or
export FRESHRSS_BASE_URL='https://www.freshrss.production.city'
```

Required env var for 1Password service account auth (on this host):

```bash
export OP_SERVICE_ACCOUNT_TOKEN="$(cat /home/clawdbot/.op_service_account_token)"
```

---

## Usage

### Unread counts

```bash
python3 scripts/freshrss.py counts
```

### List unread items

```bash
python3 scripts/freshrss.py unread --n 20 --pretty
```

### Digest (chat-friendly list)

```bash
python3 scripts/freshrss.py digest --n 20
python3 scripts/freshrss.py digest --n 20 --snippet-chars 220
```

### Article (cached body)

If an article is paywalled on the origin site, the feed/FreshRSS may still have a summary or full content.

```bash
python3 scripts/freshrss.py article --id <item-id>
python3 scripts/freshrss.py article --index 4   # 1-based index from triage/digest
python3 scripts/freshrss.py article --id <item-id> --html
```

### Triage (numbered list)

```bash
python3 scripts/freshrss.py triage --n 30
python3 scripts/freshrss.py triage --n 30 --snippet-chars 160

# actions by index
python3 scripts/freshrss.py triage --n 30 --mark-read 1,2,5
python3 scripts/freshrss.py triage --n 30 --star 1,2
python3 scripts/freshrss.py triage --n 30 --mark-unread 3
python3 scripts/freshrss.py triage --n 30 --unstar 7
python3 scripts/freshrss.py triage --n 30 --share 1,2 --annotation "Worth reading"
python3 scripts/freshrss.py triage --n 30 --unshare 4

# view starred list
python3 scripts/freshrss.py triage --starred --n 30
```

### Mark/star items (by id)

```bash
python3 scripts/freshrss.py mark-read   --id <item-id> [--id <item-id> ...]
python3 scripts/freshrss.py mark-unread --id <item-id> [--id <item-id> ...]
python3 scripts/freshrss.py star        --id <item-id> [--id <item-id> ...]
python3 scripts/freshrss.py unstar      --id <item-id> [--id <item-id> ...]
python3 scripts/freshrss.py share       --id <item-id> [--id <item-id> ...] [--annotation "..."]
python3 scripts/freshrss.py unshare     --id <item-id> [--id <item-id> ...]
```

---

## License

MIT — see `LICENSE`.
