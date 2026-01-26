# Contributing

## Principles

- **No secrets** committed to the repo.
- Prefer **runtime secret injection** (1Password `op read`) over `.env` files.
- Keep the CLI small and dependency-light.

## Local development

### Prerequisites

- Python 3.9+
- 1Password CLI (`op`) authenticated via service account token.

### Environment

```bash
export OP_SERVICE_ACCOUNT_TOKEN="$(cat /home/clawdbot/.op_service_account_token)"
export FRESHRSS_BASE_URL='https://freshrss.production.city'

# Optional overrides for where creds live in 1Password
export FRESHRSS_USER_REF='op://Aperim/FreshRSS | ProdCity | Troy/username'
export FRESHRSS_PASS_REF='op://Aperim/FreshRSS | ProdCity | Troy/api password'
```

### Run

```bash
python3 scripts/freshrss.py --help
python3 scripts/freshrss.py counts
python3 scripts/freshrss.py unread --n 20 --pretty
```

### Sanity check

```bash
python3 -m py_compile scripts/freshrss.py
```
