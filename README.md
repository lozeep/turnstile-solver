# turnstile-solver

[☕ Buy me a coffee](https://t.me/xrocket?start=inv_SRAOIRsSoUUH68F)

---

Cloudflare Turnstile token solver built on `nodriver` + a real Chrome instance.
One warm browser per site, re-navigation per token, so the Cloudflare clearance
cookie survives while every widget starts from a clean DOM.

Ships with a CLI and an HTTP server mode.

## Install

```bash
pip install -r requirements.txt
```

Chrome is auto-detected, override with `CHROME_PATH` if needed.

## CLI

```bash
python -m turnstile-solve --help
```

```
--base-url    site origin, e.g. https://example.com
--site-key    turnstile sitekey
--web-page    page that hosts the widget, defaults to --base-url
--headless    run chrome headless (default: off)
--timeout     solve timeout in seconds (default: 90)
--count       how many tokens to print (default: 1)
--keep-alive  reuse one warm browser for the whole run
--debug       verbose solver logs
```

Single token:

```bash
python -m turnstile-solve --base-url https://example.com --site-key 0x4AAAAAAA...
```

Five tokens on one warm browser:

```bash
python -m turnstile-solve --base-url https://example.com --site-key 0x4AAAAAAA... --count 5 --keep-alive --debug
```

Widget hosted on another page:

```bash
python -m turnstile-solve --base-url https://example.com --site-key 0x4AAAAAAA... --web-page https://example.com/login
```

Token goes to stdout, one per line. Errors go to stderr.

## HTTP server

```bash
python -m turnstile-solve --server --host 127.0.0.1 --port 8000
```

or directly:

```bash
python server.py
```

Endpoints:

- `GET /health` -> `{"status": "ok", "browsers": 1}`
- `POST /solve` -> `{"token": "...", "site_key": "...", "web_page": "..."}`
- `DELETE /browsers` -> stops every warm browser
- `GET /docs` -> OpenAPI UI

Request body:

```json
{
  "base_url": "https://example.com",
  "site_key": "0x4AAAAAAA...",
  "web_page": "https://example.com/login",
  "headless": false,
  "timeout": 90,
  "keep_alive": true
}
```

```bash
curl -X POST http://127.0.0.1:8000/solve -H "Content-Type: application/json" -d "{\"base_url\":\"https://example.com\",\"site_key\":\"0x4AAAAAAA...\"}"
```

The server keeps one solver per `(site_key, web_page, headless)` and serves
tokens from it. `keep_alive: false` tears the browser down after a single token.

## Python API

```python
from turnstile_solve import TurnstileSolver

solver = TurnstileSolver(
    site_key="0x4AAAAAAA...",
    page_url="https://example.com/login",
    headless=False,
)
solver.start()
try:
    print(solver.get_token())
    print(solver.get_token())
finally:
    solver.stop()
```

One-shot helper:

```python
from turnstile_solve import solve

token = solve("0x4AAAAAAA...", "https://example.com/login")
```

## Layout

```
README.md
server.py
requirements.txt
turnstile-solve.py          entry shim for python -m turnstile-solve
turnstile_solve.py          import shim
TurnStile-Solve/
  __init__.py
  __main__.py               argparse + server switch
  solver.py                 browser, widget mount, token wait
```

## Env

- `CHROME_PATH` - explicit chrome/chromium binary
- `TS_PROFILE_DIR` - base folder for persistent browser profiles
- `TS_BASE_URL`, `TS_SITE_KEY` - defaults for server mode
