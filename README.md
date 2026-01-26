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

---

## Auth / secrets

This tool expects FreshRSS credentials in 1Password (no secrets stored in repo).

Defaults (as recorded in `TOOLS.md`):
- Vault: `Aperim`
- Item: `FreshRSS | ProdCity | Troy`
- Fields: `username` + `api password`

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

### Mark items read

```bash
python3 scripts/freshrss.py mark-read --id <item-id> [--id <item-id> ...]
```

---

## License

MIT — see `LICENSE`.
