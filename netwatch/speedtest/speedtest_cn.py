"""speedtest.cn browser automation result model and text parser."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class SpeedtestCnResult:
    """Structured result parsed from speedtest.cn page text."""

    source: str = "speedtest.cn browser automation"
    download_mbps: float | None = None
    upload_mbps: float | None = None
    ping_ms: float | None = None
    jitter_ms: float | None = None
    server_name: str | None = None
    location: str | None = None
    raw_text: str | None = None
    error: str | None = None
    warning: str | None = None
    debug_screenshot_path: str | None = None

    @property
    def download_MBps(self) -> float | None:
        """Return download speed in MB/s for display."""
        return self.download_mbps / 8 if self.download_mbps is not None else None

    @property
    def upload_MBps(self) -> float | None:
        """Return upload speed in MB/s for display."""
        return self.upload_mbps / 8 if self.upload_mbps is not None else None


@dataclass(frozen=True)
class ParsedMetric:
    """Metric value with the line index where it was found."""

    value: float | None
    line_index: int | None


DOWNLOAD_ALIASES = ("下载", "download")
UPLOAD_ALIASES = ("上传", "upload")
PING_ALIASES = ("ping", "时延", "延迟")
JITTER_ALIASES = ("抖动", "jitter")
SERVER_ALIASES = ("测速点", "测试点", "服务器", "server")
LOCATION_ALIASES = ("位置", "地区", "运营商", "isp", "location")
ALL_METRIC_ALIASES = DOWNLOAD_ALIASES + UPLOAD_ALIASES + PING_ALIASES + JITTER_ALIASES
BANDWIDTH_UNIT = r"[kmg]b(?:ps|\s*/\s*s)"
ANY_UNIT = rf"(?:{BANDWIDTH_UNIT}|ms)(?![a-z])"
ANY_UNIT_RE = re.compile(rf"(?<![a-z]){ANY_UNIT}", re.IGNORECASE)
ATTACHED_UNIT_RE = re.compile(rf"\W*({ANY_UNIT})", re.IGNORECASE)
# A number may touch its own unit ("95.3Mbps", "7ms") but not other text ("5G", "v1.2").
NUMBER_RE = re.compile(
    rf"(?<![\w.])(\d+(?:\.\d+)?)(?=(?:{BANDWIDTH_UNIT}|ms)(?!\w)|(?![\w.]))",
    re.IGNORECASE,
)
MBPS_PER_UNIT_PREFIX = {"K": 0.001, "M": 1, "G": 1000}
_SPEED_WORDS = "|".join(DOWNLOAD_ALIASES + UPLOAD_ALIASES)
_LATENCY_WORDS = "|".join(PING_ALIASES + JITTER_ALIASES + ("latency",))
# "下载时延" or "Ping 下载" is latency under load: neither a speed nor the idle ping.
LOADED_LATENCY_RE = re.compile(
    rf"(?:{_SPEED_WORDS})[\s:/(]*(?:{_LATENCY_WORDS})|(?:{_LATENCY_WORDS})[\s:/(]*(?:{_SPEED_WORDS})",
    re.IGNORECASE,
)
METRIC_LINE_WORDS_RE = re.compile(
    rf"{_SPEED_WORDS}|{_LATENCY_WORDS}|速度|速率|speed|{ANY_UNIT}", re.IGNORECASE
)
INVALID_METADATA_VALUES = {
    "",
    ">",
    ">>",
    "取消",
    "确定",
    "关闭",
    "继续测速",
    "不再提醒",
    "开始测速",
    "测速",
    "允许",
    "仅这次访问时允许",
    "访问该网站时允许",
    "一律不允许",
}
METADATA_KEYWORDS = (
    "_vixtel",
    "移动",
    "联通",
    "电信",
    "mobile",
    "telecom",
    "unicom",
    "guangzhou",
    "guangdong",
    "china",
)


def parse_speedtest_cn_text(text: str) -> SpeedtestCnResult:
    """Parse speedtest.cn DOM text into a structured result without network access."""
    raw_text = text
    normalized_text = normalize_text(text)
    lines = split_clean_lines(normalized_text)
    if not lines:
        return SpeedtestCnResult(raw_text=raw_text, error="无法解析 speedtest.cn 页面文本：内容为空。")

    download = parse_metric(lines, DOWNLOAD_ALIASES, bandwidth=True)
    upload = parse_metric(lines, UPLOAD_ALIASES, bandwidth=True)
    ping = parse_metric(lines, PING_ALIASES, bandwidth=False)
    jitter = parse_metric(lines, JITTER_ALIASES, bandwidth=False)

    server_name = parse_labeled_value(lines, SERVER_ALIASES)
    location = parse_labeled_value(lines, LOCATION_ALIASES)
    if not server_name or not location:
        fallback_server, fallback_location = parse_unlabeled_server_location(lines, [download, upload, ping, jitter])
        server_name = server_name or fallback_server
        location = location or fallback_location
    server_name = server_name if is_valid_speedtest_cn_label(server_name) else None
    location = location if is_valid_speedtest_cn_label(location) else None

    result = SpeedtestCnResult(
        download_mbps=download.value,
        upload_mbps=upload.value,
        ping_ms=ping.value,
        jitter_ms=jitter.value,
        server_name=server_name,
        location=location,
        raw_text=raw_text,
    )
    missing = [
        name
        for name, value in (
            ("download", result.download_mbps),
            ("upload", result.upload_mbps),
            ("ping", result.ping_ms),
        )
        if value is None
    ]
    if missing:
        result.error = "无法从 speedtest.cn 页面文本解析必要字段：" + ", ".join(missing)
    return result


def normalize_text(text: str) -> str:
    """Normalize common punctuation and whitespace without losing page text."""
    return (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("：", ":")
        .replace("／", "/")
        .replace("Ｍ", "M")
        .replace("ｍ", "m")
        .replace("Ｂ", "B")
        .replace("ｂ", "b")
        .replace("Ｓ", "S")
        .replace("ｓ", "s")
    )


def split_clean_lines(text: str) -> list[str]:
    """Return non-empty, stripped DOM text lines."""
    return [line.strip() for line in text.splitlines() if line.strip()]


def parse_metric(lines: list[str], aliases: tuple[str, ...], *, bandwidth: bool) -> ParsedMetric:
    """Parse a metric from same-line or label-then-value-line page text."""
    labels = [
        index
        for index, line in enumerate(lines)
        if contains_alias(line, aliases) and not LOADED_LATENCY_RE.search(line)
    ]
    # Adverts and menu entries mention 下载/上传 too: use them only if the page has no plain
    # label, so that they never stand in for a measurement that is still pending.
    plain_labels = [index for index in labels if is_plain_metric_line(lines[index])]
    for label_index in plain_labels or labels:
        value_index, match = find_metric_value(lines, label_index, bandwidth=bandwidth)
        if match is None:
            continue
        unit = find_value_unit(lines, label_index, value_index, match)
        if unit is not None and is_bandwidth_unit(unit) != bandwidth:
            continue
        value = float(match.group(1))
        return ParsedMetric(value * mbps_per_unit(unit) if bandwidth else value, value_index)
    return ParsedMetric(None, None)


def is_plain_metric_line(line: str) -> bool:
    """Return True when a line holds only metric labels, numbers, and units, not a sentence."""
    return re.search(r"[^\W\d_]", METRIC_LINE_WORDS_RE.sub(" ", line)) is None


def find_metric_value(
    lines: list[str], label_index: int, *, bandwidth: bool
) -> tuple[int, re.Match[str] | None]:
    """Find a metric's number on its label line or on one of the next few lines."""
    for index in range(label_index, min(label_index + 5, len(lines))):
        if index > label_index and contains_alias(lines[index], ALL_METRIC_ALIASES):
            break
        match = find_number(lines[index], bandwidth=bandwidth)
        if match is not None:
            return index, match
    return label_index, None


def find_number(line: str, *, bandwidth: bool) -> re.Match[str] | None:
    """Match the first number not marked as the other kind of metric, ignoring thousands separators."""
    for match in NUMBER_RE.finditer(line.replace(",", "")):
        unit = attached_unit(match)
        if unit is None or is_bandwidth_unit(unit) == bandwidth:
            return match
    return None


def attached_unit(match: re.Match[str]) -> str | None:
    """Return the unit written directly after a number."""
    unit = ATTACHED_UNIT_RE.match(match.string, match.end())
    return unit.group(1) if unit else None


def find_value_unit(lines: list[str], label_index: int, value_index: int, match: re.Match[str]) -> str | None:
    """Return a value's unit: directly after it, before it, in its label, or on the line below."""
    unit = attached_unit(match)
    if unit is not None:
        return unit
    for text in (match.string[: match.start()], *lines[label_index:value_index]):
        labelled = ANY_UNIT_RE.search(text)
        if labelled:
            return labelled.group()
    next_line = lines[value_index + 1] if value_index + 1 < len(lines) else ""
    return next_line if ANY_UNIT_RE.fullmatch(next_line) else None


def is_bandwidth_unit(unit: str) -> bool:
    """Return False for the only other unit on the page, milliseconds."""
    return unit.lower() != "ms"


def mbps_per_unit(unit: str | None) -> float:
    """Return the Mbps multiplier. Case matters: Mb/s is megabits, MB/s is megabytes."""
    if unit is None:
        return 1
    # All-caps "MBPS" is styled Mbps, not megabytes.
    is_bytes = unit[1] == "B" and not unit.endswith("PS")
    return MBPS_PER_UNIT_PREFIX[unit[0].upper()] * (8 if is_bytes else 1)


def parse_labeled_value(lines: list[str], aliases: tuple[str, ...]) -> str | None:
    """Parse same-line or next-line text for server/location labels."""
    for index, line in enumerate(lines):
        alias = first_alias_in_line(line, aliases)
        if not alias:
            continue
        if not is_metadata_label_context(line, alias):
            continue
        same_line = cleanup_labeled_value(line, alias)
        if same_line:
            return same_line
        next_value = next_non_metric_text(lines, index + 1)
        if next_value:
            return next_value
    return None


def cleanup_labeled_value(line: str, alias: str) -> str | None:
    """Remove a label and separators, returning useful text when present."""
    position = line.lower().find(alias.lower())
    if position < 0:
        return None
    value = line[position + len(alias) :].strip(" :：-/|")
    if not is_valid_speedtest_cn_label(value) or looks_like_number_only(value) or contains_alias(value, ALL_METRIC_ALIASES):
        return None
    return value


def is_metadata_label_context(line: str, alias: str) -> bool:
    """Return True when an alias is being used as a metadata label, not inside UI text."""
    position = line.lower().find(alias.lower())
    if position == 0:
        return True
    return alias in SERVER_ALIASES and "更换测速点" in line


def next_non_metric_text(lines: list[str], start_index: int) -> str | None:
    """Return the next line that looks like descriptive text rather than a metric."""
    for line in lines[start_index : min(start_index + 4, len(lines))]:
        if is_candidate_text_value(line):
            return line
    return None


def parse_unlabeled_server_location(
    lines: list[str],
    metrics: list[ParsedMetric],
) -> tuple[str | None, str | None]:
    """Infer server and location from text after the final parsed metric."""
    metric_indexes = [metric.line_index for metric in metrics if metric.line_index is not None]
    if not metric_indexes:
        return None, None
    start_index = max(metric_indexes) + 1
    candidates = [line for line in lines[start_index:] if is_candidate_text_value(line)]
    server_name = candidates[0] if candidates else None
    location = candidates[1] if len(candidates) > 1 else None
    return server_name, location


def is_candidate_text_value(line: str) -> bool:
    """Return True for likely server/location text lines."""
    if not is_valid_speedtest_cn_label(line) or looks_like_number_only(line):
        return False
    if contains_alias(line, ALL_METRIC_ALIASES):
        return False
    if contains_alias(line, SERVER_ALIASES + LOCATION_ALIASES):
        return False
    lowered = line.lower()
    noisy_fragments = ("cookie", "privacy", "广告", "验证码", "登录", "注册", "下载app", "app", "权限", "位置信息")
    if any(fragment in lowered for fragment in noisy_fragments):
        return False
    return has_metadata_keyword(line)


def is_valid_speedtest_cn_label(value: str | None) -> bool:
    """Return False for UI controls, symbols, and other metadata noise."""
    if value is None:
        return False
    normalized = value.strip()
    if normalized in INVALID_METADATA_VALUES:
        return False
    if looks_like_number_only(normalized):
        return False
    if re.fullmatch(r"[\W_]+", normalized, flags=re.UNICODE):
        return False
    return True


def has_metadata_keyword(value: str) -> bool:
    """Return True for text that looks like a server, carrier, or location label."""
    lowered = value.lower()
    return any(keyword in lowered for keyword in METADATA_KEYWORDS)


def looks_like_number_only(line: str) -> bool:
    """Return True for standalone metric values."""
    return re.fullmatch(r"\d+(?:\.\d+)?\s*(?:mbps|mb/s|ms)?", line.strip(), flags=re.IGNORECASE) is not None


def contains_alias(line: str, aliases: tuple[str, ...]) -> bool:
    """Return True if a line contains any metric or metadata alias."""
    lowered = line.lower()
    return any(alias.lower() in lowered for alias in aliases)


def first_alias_in_line(line: str, aliases: tuple[str, ...]) -> str | None:
    """Return the first configured alias found in a line."""
    lowered = line.lower()
    for alias in aliases:
        if alias.lower() in lowered:
            return alias
    return None
