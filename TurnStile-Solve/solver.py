from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import random
import tempfile
import time
import warnings
from typing import Optional

import nodriver as uc
from nodriver import cdp
from nodriver.core.connection import Connection

warnings.filterwarnings("ignore", category=ResourceWarning)


def _patch_nodriver() -> None:
    if getattr(Connection.aopen, "_turnstile_patched", False):
        return

    original_open = Connection.aopen
    original_listener = Connection._listener

    async def aopen(self):
        guard = getattr(self, "_turnstile_open_lock", None)
        if guard is None:
            guard = asyncio.Lock()
            self._turnstile_open_lock = guard
        async with guard:
            alive = getattr(self, "_listener_task", None)
            if alive is not None and not alive.done():
                if self.socket is not None and not self.socket.close_code:
                    return
            await original_open(self)

    async def listener(self):
        try:
            await original_listener(self)
        except asyncio.CancelledError:
            raise
        except BaseException:
            if getattr(self, "_turnstile_closing", False):
                return
            raise

    aopen._turnstile_patched = True
    Connection.aopen = aopen
    Connection._listener = listener


_patch_nodriver()
logging.getLogger("nodriver").setLevel(logging.CRITICAL)


class TurnstileError(RuntimeError):
    pass


def find_chrome() -> str:
    env = os.environ.get("CHROME_PATH")
    if env and os.path.isfile(env):
        return env

    system = platform.system()
    if system == "Windows":
        candidates = [
            os.path.expandvars(r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ]
    elif system == "Darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    else:
        candidates = [
            "/usr/bin/google-chrome-stable",
            "/usr/bin/google-chrome",
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
        ]

    for path in candidates:
        if os.path.isfile(path):
            return path

    raise TurnstileError("chrome not found, set CHROME_PATH")


def profile_dir(identity: str) -> str:
    import hashlib

    base = os.environ.get("TS_PROFILE_DIR") or os.path.join(
        tempfile.gettempdir(), "turnstile-solve"
    )
    tag = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
    path = os.path.join(base, tag)
    os.makedirs(path, exist_ok=True)
    return path


_LOAD_API_JS = """
new Promise((resolve) => {
    if (window.turnstile && typeof window.turnstile.render === 'function') {
        resolve('ok');
        return;
    }
    let settled = false;
    const done = (value) => {
        if (settled) return;
        settled = true;
        resolve(value);
    };
    const script = document.createElement('script');
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
    script.async = true;
    script.onload = () => {
        setTimeout(() => done(window.turnstile ? 'ok' : 'api missing'), 50);
    };
    script.onerror = () => done('api blocked');
    (document.head || document.documentElement).appendChild(script);
    setTimeout(() => done(window.turnstile ? 'ok' : 'api timeout'), 20000);
})
"""

_MOUNT_JS = """
(() => {
    const KEY = __SITEKEY__;
    window.__ts_token = null;
    window.__ts_error = null;

    let box = document.getElementById('__ts_box');
    if (!box) {
        box = document.createElement('div');
        box.id = '__ts_box';
        box.style.cssText =
            'position:fixed;left:12px;top:12px;z-index:2147483647;' +
            'background:#ffffff;padding:2px;border-radius:4px;';
        (document.body || document.documentElement).appendChild(box);
    } else {
        box.innerHTML = '';
    }

    window.__ts_widget = undefined;

    try {
        window.__ts_widget = turnstile.render(box, {
            sitekey: KEY,
            theme: 'light',
            size: 'normal',
            appearance: 'always',
            callback: (token) => { window.__ts_token = token; },
            'error-callback': (code) => {
                window.__ts_error = String(code || 'error');
                return true;
            },
            'timeout-callback': () => { window.__ts_error = 'timeout'; }
        });
    } catch (err) {
        window.__ts_error = String(err && err.message ? err.message : err);
        return 'failed';
    }
    return 'rendered';
})()
"""

_READ_TOKEN_JS = """
(() => {
    if (window.__ts_token) return String(window.__ts_token);

    if (window.turnstile && window.__ts_widget !== undefined) {
        try {
            const value = turnstile.getResponse(window.__ts_widget);
            if (value) return String(value);
        } catch (err) {}
    }

    const box = document.getElementById('__ts_box');
    const scoped = box ? box.querySelector('[name="cf-turnstile-response"]') : null;
    if (scoped && scoped.value) return String(scoped.value);

    const any = document.querySelector('[name="cf-turnstile-response"]');
    if (any && any.value) return String(any.value);

    return '';
})()
"""

_READ_ERROR_JS = """
(() => window.__ts_error ? String(window.__ts_error) : '')()
"""

_RECT_JS = """
(() => {
    const pick = (root) => {
        for (const frame of root.querySelectorAll('iframe')) {
            const src = frame.src || frame.getAttribute('src') || '';
            if (!src.includes('challenges.cloudflare.com')) continue;
            const rect = frame.getBoundingClientRect();
            if (rect.width > 60 && rect.height > 20) {
                return {x: rect.x, y: rect.y, w: rect.width, h: rect.height};
            }
        }
        return null;
    };
    const box = document.getElementById('__ts_box');
    const rect = (box && pick(box)) || pick(document);
    return rect ? JSON.stringify(rect) : '';
})()
"""


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "solve timeout"
    text = str(exc).strip()
    return text or exc.__class__.__name__


class TurnstileSolver:
    def __init__(
        self,
        site_key: str,
        page_url: str,
        headless: bool = False,
        timeout: float = 90.0,
        debug: bool = False,
        profile: Optional[str] = None,
    ) -> None:
        import queue
        import threading

        self.site_key = site_key
        self.page_url = page_url
        self.headless = headless
        self.timeout = float(timeout)
        self.debug = debug
        self.profile = profile or profile_dir(f"{site_key}|{page_url}")

        self._queue = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._browser = None
        self._ready = threading.Event()
        self._boot_error: Optional[BaseException] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threading = threading

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, wait: float = 120.0) -> "TurnstileSolver":
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop.clear()
            self._ready.clear()
            self._boot_error = None
            self._thread = self._threading.Thread(
                target=self._thread_main,
                name=f"turnstile-{self.site_key[:8]}",
                daemon=True,
            )
            self._thread.start()

        if not self._ready.wait(wait):
            raise TurnstileError("browser did not start in time")
        if self._boot_error is not None:
            raise TurnstileError(describe_error(self._boot_error))
        return self

    def get_token(self, timeout: Optional[float] = None) -> str:
        from concurrent.futures import Future

        self.start()
        if not self.running:
            raise TurnstileError("solver is not running")

        budget = float(timeout or self.timeout)
        future: Future = Future()
        self._queue.put((future, budget))

        try:
            return future.result(budget + 30.0)
        except TimeoutError:
            future.cancel()
            raise TurnstileError("timed out waiting for solver") from None
        except TurnstileError:
            raise
        except Exception as exc:
            raise TurnstileError(describe_error(exc)) from exc

    def stop(self) -> None:
        self._stop.set()
        self._queue.put(None)
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=30)

    def _log(self, message: str) -> None:
        if self.debug:
            print(f"[turnstile-solve] {message}", flush=True)

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)

        try:
            loop.run_until_complete(self._open_page())
        except BaseException as exc:
            self._boot_error = exc
            self._ready.set()
            self._shutdown_loop(loop)
            return

        self._ready.set()
        self._log("browser ready")

        try:
            while not self._stop.is_set():
                try:
                    job = self._queue.get(timeout=0.5)
                except Exception:
                    continue
                if job is None:
                    break

                future, budget = job
                if future.done():
                    continue

                try:
                    token = loop.run_until_complete(
                        asyncio.wait_for(self._solve(), timeout=budget)
                    )
                except BaseException as exc:
                    if not future.done():
                        future.set_exception(
                            exc
                            if isinstance(exc, TurnstileError)
                            else TurnstileError(describe_error(exc))
                        )
                else:
                    if not future.done():
                        future.set_result(token)
        finally:
            self._shutdown_loop(loop)

    def _shutdown_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        try:
            loop.run_until_complete(self._drop_browser())
        except BaseException:
            pass
        try:
            pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
        except BaseException:
            pass
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except BaseException:
            pass
        try:
            loop.close()
        except BaseException:
            pass

    async def _ensure_browser(self):
        if self._browser is None:
            self._browser = await uc.start(
                browser_executable_path=find_chrome(),
                headless=self.headless,
                user_data_dir=self.profile,
                browser_args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-dev-shm-usage",
                    "--disable-popup-blocking",
                    "--lang=en-US",
                ],
            )
        return self._browser

    async def _open_page(self):
        browser = await self._ensure_browser()
        page = await browser.get(self.page_url)
        try:
            await page.send(cdp.page.set_bypass_csp(enabled=True))
        except BaseException:
            pass
        await asyncio.sleep(random.uniform(1.0, 2.0))
        return page

    async def _drop_browser(self) -> None:
        browser = self._browser
        self._browser = None
        if browser is None:
            return

        for target in list(getattr(browser, "_targets", [])):
            setattr(target, "_turnstile_closing", True)
            try:
                await target.aclose()
            except BaseException:
                pass

        setattr(browser, "_turnstile_closing", True)
        try:
            await browser.aclose()
        except BaseException:
            pass

        process = getattr(browser, "_process", None)
        if process is not None and getattr(process, "returncode", None) is None:
            try:
                process.terminate()
                await asyncio.wait_for(process.wait(), timeout=10)
            except BaseException:
                try:
                    process.kill()
                    await asyncio.wait_for(process.wait(), timeout=10)
                except BaseException:
                    pass

        transport = getattr(process, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except BaseException:
                pass

        setattr(browser, "_process", None)

    async def _solve(self) -> str:
        try:
            page = await self._open_page()
        except BaseException as exc:
            self._log(f"navigate failed: {describe_error(exc)}")
            await self._drop_browser()
            page = await self._open_page()

        await self._mount(page)
        return await self._wait_token(page)

    async def _eval(self, page, script: str, await_promise: bool = False) -> str:
        try:
            value = await page.evaluate(
                script, await_promise=await_promise, return_by_value=True
            )
        except BaseException as exc:
            await self._drop_browser()
            raise TurnstileError(f"page evaluate failed: {describe_error(exc)}") from None

        if isinstance(value, str):
            return value
        if value is True:
            return "ok"
        return ""

    async def _mount(self, page) -> None:
        api = await self._eval(page, _LOAD_API_JS, await_promise=True)
        if api != "ok":
            raise TurnstileError(f"turnstile api unavailable: {api or 'unknown'}")

        script = _MOUNT_JS.replace("__SITEKEY__", json.dumps(self.site_key))
        state = await self._eval(page, script)
        if state != "rendered":
            error = await self._eval(page, _READ_ERROR_JS)
            raise TurnstileError(f"widget mount failed: {error or state or 'unknown'}")

        await asyncio.sleep(random.uniform(1.2, 2.2))

    async def _read_token(self, page) -> str:
        token = await self._eval(page, _READ_TOKEN_JS)
        if len(token) > 20:
            return token
        return ""

    async def _read_error(self, page) -> str:
        return await self._eval(page, _READ_ERROR_JS)

    async def _rect(self, page) -> Optional[dict]:
        raw = await self._eval(page, _RECT_JS)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    async def _wait_token(self, page) -> str:
        budget = max(15.0, self.timeout - 8.0)
        deadline = time.monotonic() + budget
        warmup = time.monotonic() + random.uniform(5.0, 8.0)
        clicks = 0
        last_click = 0.0
        error_reads = 0
        rect: Optional[dict] = None

        while time.monotonic() < deadline:
            token = await self._read_token(page)
            if token:
                self._log(f"token after {clicks} click(s)")
                return token

            error = await self._read_error(page)
            if error:
                error_reads += 1
                if error_reads >= 25:
                    raise TurnstileError(f"widget error: {error}")
            else:
                error_reads = 0

            now = time.monotonic()
            if now >= warmup and clicks < 3 and (last_click == 0.0 or now - last_click >= 7.0):
                rect = await self._rect(page) or rect
                await self._click(page, rect)
                last_click = time.monotonic()
                clicks += 1
                await asyncio.sleep(random.uniform(1.0, 1.6))
                continue

            await asyncio.sleep(random.uniform(0.25, 0.45))

        raise TurnstileError("token not produced in time")

    async def _click(self, page, rect: Optional[dict]) -> None:
        if rect:
            x = rect["x"] + 30 + random.uniform(-2.0, 2.0)
            y = rect["y"] + rect["h"] / 2 + random.uniform(-2.0, 2.0)
        else:
            x = 40 + random.uniform(-2.0, 2.0)
            y = 40 + random.uniform(-2.0, 2.0)

        start_x = x - random.uniform(90.0, 170.0)
        start_y = y - random.uniform(20.0, 60.0)

        await page.send(
            cdp.input_.dispatch_mouse_event("mouseMoved", x=start_x, y=start_y, buttons=0)
        )
        await asyncio.sleep(random.uniform(0.15, 0.3))

        steps = random.randint(4, 8)
        for index in range(1, steps + 1):
            ratio = index / steps
            move_x = start_x + (x - start_x) * ratio + random.uniform(-1.5, 1.5)
            move_y = start_y + (y - start_y) * ratio + random.uniform(-1.5, 1.5)
            await page.send(
                cdp.input_.dispatch_mouse_event("mouseMoved", x=move_x, y=move_y, buttons=0)
            )
            await asyncio.sleep(random.uniform(0.02, 0.06))

        await page.send(
            cdp.input_.dispatch_mouse_event(
                "mousePressed",
                x=x,
                y=y,
                button=cdp.input_.MouseButton.LEFT,
                buttons=1,
                click_count=1,
            )
        )
        await asyncio.sleep(random.uniform(0.06, 0.14))
        await page.send(
            cdp.input_.dispatch_mouse_event(
                "mouseReleased",
                x=x,
                y=y,
                button=cdp.input_.MouseButton.LEFT,
                buttons=0,
                click_count=1,
            )
        )
        self._log(f"click at ({x:.0f},{y:.0f})")


def solve(
    site_key: str,
    page_url: str,
    headless: bool = False,
    timeout: float = 90.0,
) -> str:
    solver = TurnstileSolver(
        site_key=site_key,
        page_url=page_url,
        headless=headless,
        timeout=timeout,
    )
    try:
        return solver.get_token()
    finally:
        solver.stop()
