"""Experimental speedtest.cn browser automation."""

from __future__ import annotations

import importlib.util
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from netwatch.speedtest.speedtest_cn import SpeedtestCnResult, parse_speedtest_cn_text

SPEEDTEST_CN_URL = "https://www.speedtest.cn/"
DESKTOP_CHROME_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
DEFAULT_CONTEXT_OPTIONS = {
    "user_agent": DESKTOP_CHROME_USER_AGENT,
    "viewport": {"width": 1440, "height": 900},
    "locale": "zh-CN",
    "timezone_id": "Asia/Shanghai",
    "geolocation": {"longitude": 113.2644, "latitude": 23.1291},
    "permissions": ["geolocation"],
    "extra_http_headers": {"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
}
HEADLESS_HTTP2_RETRY_ARGS = [
    "--disable-http2",
    "--disable-blink-features=AutomationControlled",
]
RESULT_POLL_SECONDS = 2
# The page updates its readings live, so a value is final only once it stops moving.
STABLE_READINGS_REQUIRED = 3
UNSETTLED_RESULT_ERROR = "下载/上传读数仍为 0 或仍在变化，无法确认测速已结束。"
UNCONFIRMED_RESULT_WARNING = "读数未完全确认：结果在页面上停留的时间太短，可能与最终值略有出入。"
PLAYWRIGHT_INSTALL_HINT = (
    "Playwright is not installed.\n"
    "Install with:\n"
    "pip install playwright\n"
    "playwright install chromium"
)
VERIFICATION_REQUIRED_ERROR = (
    "speedtest.cn 页面要求人工安全验证（滑块/验证码），后台测速已停止。"
    "请在浏览器中打开 speedtest.cn 完成网页测速。"
)


class PageVerificationRequired(Exception):
    """The page is waiting for a person, not a missing speedtest button."""


@dataclass(frozen=True)
class BrowserAutomationOptions:
    """Options for the experimental speedtest.cn browser automation."""

    headless: bool = True
    timeout_seconds: int = 90
    debug_screenshot: bool = False


@dataclass
class ReadingHistory:
    """Decide from successive polls whether the page's live readings are final."""

    latest: SpeedtestCnResult | None = None
    sightings: int = 0  # Polls that showed the latest reading.
    consecutive: int = 0  # The same, counted without a gap.
    missing: int = 0  # Polls since any reading was last shown.

    def add(self, result: SpeedtestCnResult) -> None:
        """Record one poll."""
        reading = get_measured_reading(result)
        if reading is None:
            self.consecutive = 0
            self.missing += 1
            return
        if self.latest is None or reading != get_measured_reading(self.latest):
            self.sightings = self.consecutive = 0
        self.latest = result
        self.sightings += 1
        self.consecutive += 1
        self.missing = 0

    @property
    def is_confirmed(self) -> bool:
        """Return True once the latest reading has stood still long enough."""
        return self.consecutive >= STABLE_READINGS_REQUIRED

    @property
    def is_usable(self) -> bool:
        """Return True when the latest reading was seen more than once, so it was not mid-change."""
        return self.sightings >= 2

    @property
    def has_ended(self) -> bool:
        """Return True when more polling would not improve the result."""
        return self.is_confirmed or (self.is_usable and self.missing >= STABLE_READINGS_REQUIRED)


def is_playwright_available() -> bool:
    """Return True when Playwright can be imported."""
    return importlib.util.find_spec("playwright") is not None


def run_speedtest_cn_browser_automation(
    options: BrowserAutomationOptions | None = None,
    progress_callback: Callable[[str], None] | None = None,
) -> SpeedtestCnResult:
    """Run experimental speedtest.cn browser automation and parse DOM text."""
    options = options or BrowserAutomationOptions()
    emitted_progress: set[str] = set()

    def emit_once(message: str) -> None:
        if message in emitted_progress:
            return
        emitted_progress.add(message)
        emit_progress(progress_callback, message)

    sync_playwright, playwright_timeout_error = load_sync_playwright()
    if sync_playwright is None or playwright_timeout_error is None:
        return SpeedtestCnResult(error=PLAYWRIGHT_INSTALL_HINT)

    result = run_speedtest_cn_browser_attempt(
        options=options,
        sync_playwright=sync_playwright,
        playwright_timeout_error=playwright_timeout_error,
        progress_callback=emit_once,
    )
    if options.headless and is_http2_protocol_error(result.error):
        retry_result = run_speedtest_cn_browser_attempt(
            options=options,
            sync_playwright=sync_playwright,
            playwright_timeout_error=playwright_timeout_error,
            launch_args=HEADLESS_HTTP2_RETRY_ARGS,
            progress_callback=emit_once,
        )
        if retry_result.error and (is_http2_protocol_error(retry_result.error) or not retry_result.raw_text):
            retry_result.error = friendly_http2_error(retry_result.error)
        return retry_result
    if result.error and is_http2_protocol_error(result.error):
        result.error = friendly_http2_error(result.error)
    return result


def run_speedtest_cn_browser_attempt(
    *,
    options: BrowserAutomationOptions,
    sync_playwright: Callable[..., Any],
    playwright_timeout_error: type[Exception],
    launch_args: list[str] | None = None,
    progress_callback: Callable[[str], None] | None = None,
) -> SpeedtestCnResult:
    """Run one browser automation attempt."""
    browser = None
    context = None
    page = None
    last_text = ""
    last_parse_error = "DOM 文本无法解析。"
    detected_fields: set[str] = set()
    readings = ReadingHistory()

    try:
        with sync_playwright() as playwright:
            launch_kwargs: dict[str, Any] = {"headless": options.headless}
            if launch_args:
                launch_kwargs["args"] = launch_args
            emit_progress(progress_callback, "正在启动后台浏览器...")
            browser = playwright.chromium.launch(**launch_kwargs)
            context = browser.new_context(**DEFAULT_CONTEXT_OPTIONS)
            grant_geolocation_permission(context)
            page = context.new_page()
            try:
                page.goto(SPEEDTEST_CN_URL, wait_until="domcontentloaded", timeout=30_000)
                emit_progress(progress_callback, "已打开 speedtest.cn")
            except Exception as exc:
                screenshot_path = save_debug_screenshot(page, options.debug_screenshot)
                if isinstance(exc, playwright_timeout_error):
                    error_message = f"speedtest.cn browser automation 超时：{exc}"
                else:
                    error_message = friendly_goto_error(exc)
                return SpeedtestCnResult(
                    raw_text=last_text,
                    error=append_screenshot_path(error_message, screenshot_path),
                    debug_screenshot_path=screenshot_path,
                )
            check_page_verification(page)
            dismiss_common_overlays(page)
            dismiss_speedtest_cn_prompts(page)
            check_page_verification(page)
            emit_progress(progress_callback, "已处理页面提示")

            speedtest_button = find_speedtest_button(page)
            check_page_verification(page)
            if speedtest_button is None:
                screenshot_path = save_debug_screenshot(page, options.debug_screenshot)
                return SpeedtestCnResult(
                    raw_text=get_body_text(page),
                    error=append_screenshot_path("未找到 speedtest.cn 测速按钮。", screenshot_path),
                    debug_screenshot_path=screenshot_path,
                )
            emit_progress(progress_callback, "已找到测速按钮")
            speedtest_button.click(timeout=5_000)
            emit_progress(progress_callback, "已点击测速按钮，正在测速...")
            dismiss_speedtest_cn_prompts(page)
            check_page_verification(page)

            deadline = time.monotonic() + max(0, options.timeout_seconds)
            while time.monotonic() < deadline:
                check_page_verification(page)
                last_text = get_body_text(page)
                check_page_verification(page)
                parsed = parse_speedtest_cn_text(last_text)
                last_parse_error = parsed.error or UNSETTLED_RESULT_ERROR
                emit_result_field_progress(progress_callback, parsed, detected_fields)
                readings.add(parsed)
                if readings.has_ended:
                    break
                time.sleep(RESULT_POLL_SECONDS)

            screenshot_path = save_debug_screenshot(page, options.debug_screenshot)
            if readings.latest is not None and readings.is_usable:
                result = readings.latest
                result.debug_screenshot_path = screenshot_path
                if readings.is_confirmed:
                    emit_progress(progress_callback, "测速完成，正在生成结果...")
                else:
                    result.warning = UNCONFIRMED_RESULT_WARNING
                    emit_progress(progress_callback, "读数未完全确认，正在生成结果...")
                return result
            return SpeedtestCnResult(
                raw_text=last_text,
                error=append_screenshot_path(
                    f"测速未完成或 DOM 文本无法解析：{last_parse_error}",
                    screenshot_path,
                ),
                debug_screenshot_path=screenshot_path,
            )
    except PageVerificationRequired:
        return SpeedtestCnResult(error=VERIFICATION_REQUIRED_ERROR)
    except KeyboardInterrupt:
        return SpeedtestCnResult(error="已取消 speedtest.cn browser automation。")
    except playwright_timeout_error as exc:
        if has_visible_verification(page):
            return SpeedtestCnResult(error=VERIFICATION_REQUIRED_ERROR)
        screenshot_path = save_debug_screenshot(page, options.debug_screenshot)
        return SpeedtestCnResult(
            raw_text=last_text,
            error=append_screenshot_path(f"speedtest.cn browser automation 超时：{exc}", screenshot_path),
            debug_screenshot_path=screenshot_path,
        )
    except Exception as exc:
        if has_visible_verification(page):
            return SpeedtestCnResult(error=VERIFICATION_REQUIRED_ERROR)
        screenshot_path = save_debug_screenshot(page, options.debug_screenshot)
        return SpeedtestCnResult(
            raw_text=last_text,
            error=append_screenshot_path(f"speedtest.cn browser automation 失败：{exc}", screenshot_path),
            debug_screenshot_path=screenshot_path,
        )
    finally:
        close_quietly(context)
        close_quietly(browser)


def get_measured_reading(result: SpeedtestCnResult) -> tuple[float, float] | None:
    """Return download/upload once every field is present and neither is a zero placeholder."""
    if result.ping_ms is None or not result.download_mbps or not result.upload_mbps:
        return None
    return result.download_mbps, result.upload_mbps


def is_http2_protocol_error(message: str | None) -> bool:
    """Return True for the known speedtest.cn headless HTTP/2 failure."""
    if not message:
        return False
    return "ERR_HTTP2_PROTOCOL_ERROR" in message or "net::ERR_HTTP2_PROTOCOL_ERROR" in message


def emit_progress(callback: Callable[[str], None] | None, message: str) -> None:
    """Emit a short progress message when a callback is registered."""
    if callback:
        callback(message)


def emit_result_field_progress(
    callback: Callable[[str], None] | None,
    result: SpeedtestCnResult,
    detected_fields: set[str],
) -> None:
    """Emit progress when result fields first appear in DOM text."""
    field_messages = (
        ("ping", result.ping_ms, "已检测到 Ping 结果"),
        ("download", result.download_mbps, "已检测到下载结果"),
        ("upload", result.upload_mbps, "已检测到上传结果"),
    )
    for field_name, value, message in field_messages:
        if value is None or field_name in detected_fields:
            continue
        detected_fields.add(field_name)
        emit_progress(callback, message)


def friendly_goto_error(exc: Exception) -> str:
    """Convert a page.goto exception into a user-facing error."""
    message = str(exc)
    if is_http2_protocol_error(message):
        return friendly_http2_error(message)
    return f"后台浏览器访问 speedtest.cn 失败：{message}"


def friendly_http2_error(message: str | None = None) -> str:
    """Return a concise, actionable HTTP/2 headless failure message."""
    return "\n".join(
        [
            "speedtest.cn 在 headless Chromium 下访问失败：ERR_HTTP2_PROTOCOL_ERROR。",
            "这可能是网站/CDN/HTTP2 对 headless 浏览器不兼容或限制。",
            "请尝试：",
            "1. 稍后重试。",
            "2. 使用 speedtest.cn 网页对照测速。",
            "3. 使用 Ookla / LibreSpeed 后端。",
        ]
    )


def load_sync_playwright() -> tuple[Callable[..., Any] | None, type[Exception] | None]:
    """Import Playwright lazily so netwatch-cli can start without it."""
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, None
    return sync_playwright, PlaywrightTimeoutError


def dismiss_common_overlays(page: Any) -> None:
    """Best-effort close for ordinary popups, without bypassing CAPTCHA or risk controls."""
    for text in ("同意", "接受", "我知道了", "关闭", "跳过", "×"):
        if has_visible_verification(page):
            return
        try:
            page.get_by_text(text, exact=True).click(timeout=1_000)
        except Exception:
            continue


def dismiss_speedtest_cn_prompts(page: Any) -> None:
    """Dismiss known speedtest.cn in-page prompts without touching ads or CAPTCHA."""
    for text in ("不再提醒", "继续测速"):
        locator_factories = (
            lambda text=text: page.get_by_text(text),
            lambda text=text: first_locator(page.locator(f"text={text}")),
        )
        for locator_factory in locator_factories:
            if has_visible_verification(page):
                return
            try:
                locator_factory().click(timeout=2_000)
                return
            except Exception:
                continue


def grant_geolocation_permission(context: Any) -> None:
    """Best-effort geolocation permission grant for the isolated Playwright context."""
    try:
        context.grant_permissions(["geolocation"], origin=SPEEDTEST_CN_URL.rstrip("/"))
    except Exception:
        pass


def find_speedtest_button(page: Any) -> Any | None:
    """Find the first visible speedtest button from several DOM locator strategies."""
    locator_factories = (
        # Current homepage uses a div, not a button; avoid navigation/ad text.
        lambda: page.locator(".start-speed-circle:visible"),
        lambda: page.get_by_text("测速", exact=True),
        lambda: page.get_by_text("开始测速"),
        lambda: first_locator(page.locator("text=测速")),
        lambda: first_locator(page.locator("button").filter(has_text="测速")),
    )
    for locator_factory in locator_factories:
        if has_visible_verification(page):
            return None
        try:
            locator = locator_factory()
            locator.click(timeout=5_000, trial=True)
            return locator
        except Exception:
            continue
    return None


def has_visible_verification(page: Any) -> bool:
    """Recognize the observed page challenge without interacting with it."""
    if page is None:
        return False
    for selector in (
        ".tencent-captcha-dy__header-text:visible",
        ".tencent-captcha-dy__footer-title:visible",
    ):
        try:
            if first_locator(page.locator(selector)).is_visible():
                return True
        except Exception:
            continue
    return False


def check_page_verification(page: Any) -> None:
    """Stop the attempt when its DOM is waiting for manual verification."""
    if has_visible_verification(page):
        raise PageVerificationRequired


def click_speedtest_button(page: Any) -> bool:
    """Click the first visible speedtest button from several DOM locator strategies."""
    locator = find_speedtest_button(page)
    if locator is None:
        return False
    try:
        locator.click(timeout=5_000)
        return True
    except Exception:
        return False


def first_locator(locator: Any) -> Any:
    """Return first locator for real Playwright and simple test fakes."""
    first = getattr(locator, "first", None)
    if first is None:
        return locator
    return first() if callable(first) else first


def get_body_text(page: Any) -> str:
    """Read full page body text from DOM."""
    if page is None:
        return ""
    return page.locator("body").inner_text(timeout=5_000)


def save_debug_screenshot(page: Any, enabled: bool) -> str | None:
    """Save a debug screenshot only when explicitly requested."""
    if not enabled or page is None:
        return None
    try:
        debug_dir = Path("~/.netwatch/debug/").expanduser()
        debug_dir.mkdir(parents=True, exist_ok=True)
        path = debug_dir / f"speedtest-cn-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
        page.screenshot(path=str(path))
        return str(path)
    except Exception:
        return None


def append_screenshot_path(message: str, screenshot_path: str | None) -> str:
    """Attach screenshot path to a user-facing message when available."""
    if not screenshot_path:
        return message
    return f"{message}\nDebug screenshot: {screenshot_path}"


def close_quietly(resource: Any) -> None:
    """Close a Playwright resource, ignoring cleanup failures."""
    if resource is None:
        return
    try:
        resource.close()
    except Exception:
        pass
