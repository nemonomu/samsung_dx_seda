import html
import json
import os
from dataclasses import dataclass, field

import requests


ZENROWS_API_URL = "https://api.zenrows.com/v1/"
ZENROWS_PROXY_COUNTRY = "br"


PROFILE_PARAMS = {
    # Plain API request. Cheapest baseline; expected to fail on protected Magalu pages but useful for comparison.
    "basic_html": {},
    # Cheapest adaptive probe for listing/detail HTML. ZenRows decides whether JS/proxy is needed.
    "auto_html": {
        "mode": "auto",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
    },
    # Adaptive mode plus browser-like headers. Useful when the site expects referer/language context.
    "auto_custom_headers": {
        "mode": "auto",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "custom_headers": "true",
    },
    # Browser rendering without residential proxy. Confirms whether JavaScript alone is enough.
    "js_html": {
        "js_render": "true",
        "wait": "5000",
        "block_resources": "image,media,font,stylesheet",
    },
    # Brazil residential IP, no browser rendering. Good first attempt for SSR __NEXT_DATA__.
    "premium_html": {
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
    },
    # Protected-page baseline: browser rendering plus Brazil residential proxy.
    "js_premium_html": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "wait": "5000",
        "block_resources": "image,media,font,stylesheet",
    },
    # Same as protected baseline but asks ZenRows to expose original target status for diagnostics.
    "js_premium_original_status": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "wait": "5000",
        "original_status": "true",
        "block_resources": "image,media,font,stylesheet",
    },
    # JSON response without premium proxy. Lower-cost XHR check when IP reputation is not the issue.
    "json_response_light": {
        "js_render": "true",
        "json_response": "true",
        "wait": "3000",
        "block_resources": "image,media,font,stylesheet",
    },
    # Browser-rendered full PDP HTML. Use for diagnosing AI summary / __NEXT_DATA__ availability.
    "pdp_js_full": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "wait": "8000",
        "block_resources": "image,media,font,stylesheet",
    },
    # Extract only the Next.js data script. Lower response size than full PDP HTML.
    "pdp_next_data": {
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "css_extractor": json.dumps({"next_data": "script#__NEXT_DATA__"}, separators=(",", ":")),
    },
    # Browser-rendered full listing HTML. Use for diagnosing whether Magalu renders Next data or a challenge page.
    "listing_js_full": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "wait": "8000",
        "block_resources": "image,media,font,stylesheet",
    },
    # Browser-rendered listing extraction with fixed wait. Faster failure than wait_for on protected pages.
    "listing_next_data_js_wait": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "wait": "8000",
        "block_resources": "image,media,font,stylesheet",
        "css_extractor": json.dumps({"next_data": "script#__NEXT_DATA__"}, separators=(",", ":")),
    },
    # Browser-rendered listing extraction. Use when HTML-only listing returns an Akamai/challenge page.
    "listing_next_data_js": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "wait_for": "script#__NEXT_DATA__",
        "block_resources": "image,media,font,stylesheet",
        "css_extractor": json.dumps({"next_data": "script#__NEXT_DATA__"}, separators=(",", ":")),
    },
    # Browser-rendered fallback for PDP pages when premium-only SSR is blocked/incomplete.
    "pdp_next_data_js": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "wait_for": "script#__NEXT_DATA__",
        "block_resources": "image,media,font,stylesheet",
        "css_extractor": json.dumps({"next_data": "script#__NEXT_DATA__"}, separators=(",", ":")),
    },
    # Expensive discovery mode. Use only for 1-2 reference captures.
    "xhr_discovery": {
        "js_render": "true",
        "premium_proxy": "true",
        "proxy_country": ZENROWS_PROXY_COUNTRY,
        "json_response": "true",
        "wait": "3000",
        "block_resources": "image,media,font,stylesheet",
    },
}


@dataclass
class ZenRowsResult:
    success: bool
    url: str
    profile: str
    status_code: int = 0
    text: str = ""
    error: str = ""
    params: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)
    estimated_multiplier: str = ""


def _retailer_default(name, fallback):
    retailer = os.getenv("SEDA_ACTIVE_RETAILER", "").strip().upper()
    if not retailer:
        return fallback
    return os.getenv(f"SEDA_{retailer}_DEFAULT_{name}", fallback)


def enabled():
    value = os.getenv("SEDA_ALLOW_ZENROWS")
    if value is None:
        value = _retailer_default("ALLOW_ZENROWS", "0")
    return value.lower() in {"1", "true", "yes", "y"}


def dry_run():
    value = os.getenv("SEDA_ZENROWS_DRY_RUN")
    if value is None:
        value = _retailer_default("ZENROWS_DRY_RUN", "1")
    return value.lower() not in {"0", "false", "no", "n"}


def api_key():
    return os.getenv("ZENROWS_API_KEY", "").strip()


def _policy_error():
    if not enabled():
        return "zenrows_disabled"
    if dry_run():
        return "zenrows_dry_run"
    return ""


def preflight_error():
    """Local configuration only. No provider call or credential validation."""
    return _policy_error() or ("" if api_key() else "key_missing")


def build_params(profile, extra=None):
    profile = profile or os.getenv("SEDA_ZENROWS_PROFILE", "auto_html")
    params = dict(PROFILE_PARAMS.get(profile, PROFILE_PARAMS["auto_html"]))
    session_id = os.getenv("SEDA_ZENROWS_SESSION_ID", "").strip()
    if session_id:
        params["session_id"] = session_id
    if os.getenv("SEDA_ZENROWS_CUSTOM_HEADERS", "0").lower() in {"1", "true", "yes", "y"}:
        params["custom_headers"] = "true"
    if extra:
        params.update({key: value for key, value in extra.items() if value not in (None, "")})
    if _supports_proxy_country(params):
        params["proxy_country"] = ZENROWS_PROXY_COUNTRY
    else:
        params.pop("proxy_country", None)
    return params


def _supports_proxy_country(params):
    if str(params.get("mode", "")).lower() == "auto":
        return True
    return str(params.get("premium_proxy", "")).lower() == "true"


def estimated_multiplier(params):
    if params.get("mode") == "auto":
        return "auto:1x/5x/10x/25x_success_only"
    js = str(params.get("js_render", "")).lower() == "true"
    premium = str(params.get("premium_proxy", "")).lower() == "true"
    if js and premium:
        return "25x"
    if premium:
        return "10x"
    if js:
        return "5x"
    return "1x"


def request_url(url, profile=None, timeout=None, extra=None, extra_headers=None):
    return _request_target(
        url,
        profile=profile,
        timeout=timeout,
        extra=extra,
        extra_headers=extra_headers,
    )


def request_json(url, payload, profile=None, timeout=None, extra=None, extra_headers=None):
    """Forward one JSON POST through the centralized ZenRows client."""
    return _request_target(
        url,
        profile=profile,
        timeout=timeout,
        extra=extra,
        extra_headers=extra_headers,
        method="POST",
        json_payload=payload,
    )


def _request_target(
    url,
    profile=None,
    timeout=None,
    extra=None,
    extra_headers=None,
    method="GET",
    json_payload=None,
):
    profile = profile or os.getenv("SEDA_ZENROWS_PROFILE", "auto_html")
    if profile not in PROFILE_PARAMS:
        return ZenRowsResult(
            False,
            url,
            profile,
            error=f"unknown_profile:{profile}",
            params={},
        )
    params = build_params(profile, extra=extra)
    params["url"] = url
    multiplier = estimated_multiplier(params)
    public_params = {key: value for key, value in params.items() if key != "apikey"}

    issue = _policy_error()
    if issue:
        return ZenRowsResult(False, url, profile, error=issue, params=public_params, estimated_multiplier=multiplier)
    key = api_key()
    if not key:
        return ZenRowsResult(False, url, profile, error="key_missing", params=public_params, estimated_multiplier=multiplier)

    params["apikey"] = key
    timeout = int(timeout or os.getenv("SEDA_ZENROWS_TIMEOUT", os.getenv("ZENROWS_TIMEOUT", "180")))
    headers = {}
    if params.get("custom_headers") == "true":
        headers = {
            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "accept-language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "referer": "https://www.magazineluiza.com.br/",
        }
    if extra_headers:
        headers.update({key: value for key, value in extra_headers.items() if value not in (None, "")})
    try:
        from ..zenrows_usage import (
            record_http_request_attempt,
            usage_required,
        )

        usage_recorded = record_http_request_attempt(
            method,
            profile,
            multiplier,
        )
        if usage_required() and not usage_recorded:
            return ZenRowsResult(
                False,
                url,
                profile,
                error="usage_tracking_error:not_started",
                params=public_params,
                estimated_multiplier=multiplier,
            )
    except Exception as exc:
        required = os.getenv(
            "SEDA_ZENROWS_USAGE_REQUIRED",
            "0",
        ).strip().lower() in {"1", "true", "yes", "y"}
        if required:
            return ZenRowsResult(
                False,
                url,
                profile,
                error=f"usage_tracking_error:{type(exc).__name__}",
                params=public_params,
                estimated_multiplier=multiplier,
            )
    try:
        if method == "POST":
            response = requests.post(
                ZENROWS_API_URL,
                params=params,
                headers=headers,
                json=json_payload,
                timeout=timeout,
            )
        else:
            response = requests.get(
                ZENROWS_API_URL,
                params=params,
                headers=headers,
                timeout=timeout,
            )
    except (requests.exceptions.Timeout, TimeoutError):
        # Normalize timeout subclasses before inheritance information is lost.
        # Never persist the exception text: prepared URLs may contain the key.
        return ZenRowsResult(
            False,
            url,
            profile,
            error="request_error:Timeout",
            params=public_params,
            estimated_multiplier=multiplier,
        )
    except requests.exceptions.ConnectionError:
        return ZenRowsResult(
            False,
            url,
            profile,
            error="request_error:ConnectionError",
            params=public_params,
            estimated_multiplier=multiplier,
        )
    except Exception as exc:
        # requests exceptions may include the full prepared ZenRows URL. That URL
        # contains the API key in its query string, so never persist str(exc).
        return ZenRowsResult(
            False,
            url,
            profile,
            error=f"request_error:{type(exc).__name__}",
            params=public_params,
            estimated_multiplier=multiplier,
        )

    tracked_headers = {
        key: response.headers.get(key, "")
        for key in ("X-Request-Cost", "Concurrency-Limit", "Concurrency-Remaining", "X-Request-Id")
        if response.headers.get(key, "")
    }
    return ZenRowsResult(
        success=response.ok and bool(response.text),
        url=url,
        profile=profile,
        status_code=response.status_code,
        text=response.text or "",
        error="" if response.ok else f"http_{response.status_code}",
        params=public_params,
        headers=tracked_headers,
        estimated_multiplier=multiplier,
    )


def fetch_html(url, profile=None, timeout=None):
    return request_url(url, profile=profile or os.getenv("SEDA_ZENROWS_HTML_PROFILE", "auto_html"), timeout=timeout)


def fetch_listing_next_data_html(url, profile=None, timeout=None):
    current_profile = profile or os.getenv("SEDA_ZENROWS_LISTING_PROFILE", "listing_js_full")
    result = request_url(url, profile=current_profile, timeout=timeout)
    html_text = _result_to_next_data_html(result.text)
    if html_text:
        result.text = html_text
    return result


def fetch_pdp_rendered_html(url, profile=None, timeout=None):
    current_profile = profile or os.getenv("SEDA_ZENROWS_DETAIL_PROFILE", "js_premium_original_status")
    return request_url(url, profile=current_profile, timeout=timeout)


def fetch_next_data_html(url, profile=None, timeout=None):
    explicit_profile = profile is not None
    profiles = [profile] if explicit_profile else [os.getenv("SEDA_ZENROWS_PDP_PROFILE", "pdp_next_data")]
    if not explicit_profile and os.getenv("SEDA_ZENROWS_PDP_ESCALATE_JS", "1").lower() not in {"0", "false", "no", "n"}:
        if "pdp_next_data_js" not in profiles:
            profiles.append("pdp_next_data_js")

    last = None
    for current_profile in profiles:
        result = request_url(url, profile=current_profile, timeout=timeout)
        last = result
        html_text = _result_to_next_data_html(result.text)
        if html_text:
            result.text = html_text
            result.success = True
            return result
        if result.error in {"zenrows_disabled", "zenrows_dry_run", "key_missing"}:
            return result
    return last or ZenRowsResult(False, url, profile or "pdp_next_data", error="not_attempted")


def _result_to_next_data_html(text):
    if not text:
        return ""
    if "__NEXT_DATA__" in text:
        return text
    try:
        parsed = json.loads(text)
    except ValueError:
        return ""
    next_data = parsed.get("next_data") if isinstance(parsed, dict) else ""
    if isinstance(next_data, list):
        next_data = next((item for item in next_data if item), "")
    if not isinstance(next_data, str) or not next_data.strip():
        return ""
    return '<script id="__NEXT_DATA__" type="application/json">' + html.escape(next_data, quote=False) + "</script>"

