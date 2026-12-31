"""Shared rank and failover checks for Casas Bahia mode 3."""
import os

from seda.step00_config import CASAS_BAHIA_URLS_BY_PRODUCT_LINE, normalized_product_url, product_line

FAILURE_LIMIT = 5


class Failures:
    """Independent streaks per route. Repeating one failed item cannot trip a route."""

    def __init__(self):
        self.failed = {}

    def blocked(self, route):
        return enabled() and len(self.failed.get(route, ())) >= FAILURE_LIMIT

    def record(self, route, item, success):
        if not enabled():
            return
        if success:
            self.failed.pop(route, None)
        elif not self.blocked(route):
            self.failed.setdefault(route, set()).add(item)
            if self.blocked(route):
                print(f"[seda] casas mode=3 route={route} consecutive_failures={FAILURE_LIMIT} "
                      "switching_to_backup", flush=True)


listing_failures = Failures()
detail_failures = Failures()


def detail_call(method, item, fetch, *args, **kwargs):
    if detail_failures.blocked(method):
        return {"success": False, "error": "failure_streak"}
    try:
        result = fetch(*args, **kwargs)
    except Exception as exc:
        if not enabled():
            raise
        result = {"success": False, "error": type(exc).__name__}
    # An explicitly empty pickup response is not a transport failure.
    detail_failures.record(method, item, result.get("success") or result.get("error") == "empty_pickup")
    return result


def listing_route(url, method):
    from .browser_listing import _request_identity
    if not enabled():
        return method, ""
    path, page, sort = _request_identity(url)
    return (path, sort, method), page


class IncompleteListing(SystemExit):
    """A partial listing may be inspected, but cannot be published."""


def enabled():
    return (product_line() in CASAS_BAHIA_URLS_BY_PRODUCT_LINE
            and os.getenv("SEDA_CASAS_BAHIA_LISTING_MODE", "").strip() == "3"
            and os.getenv("SEDA_CASAS_BAHIA_SELENIUMBASE") == "1")


def publication_policy():
    return f"contiguous_{product_line().lower()}"


def target(run_id):
    name, default = (("SEDA_BSR_TARGET_SIZE", "100") if run_id == "bsr"
                     else ("SEDA_TARGET_SIZE", "300"))
    size = int(os.getenv(name, default))
    if size <= 0:
        raise ValueError(f"{name} must be positive")
    return size


def pages(run_id, configured, maximum, failures, retry_history):
    """Never move past a gap. The caller stops after enough unique rows or no growth."""
    prefix = "SEDA_BSR" if run_id == "bsr" else "SEDA_MAIN"
    explicit = os.getenv(f"{prefix}_PAGE_LIST", os.getenv("SEDA_PAGE_LIST", "")).strip()
    if not configured or configured != list(range(1, len(configured) + 1)):
        raise IncompleteListing(f"[seda] {run_id} expected consecutive pages starting at 1")
    limit = min(len(configured), maximum) if explicit else maximum
    for page in range(1, limit + 1):
        yield page
        if failures:
            # Each fetch has already traversed the mode-3 backup chain.
            retry_history.append(failures.pop())
            print(f"[seda] casas {run_id} page={page} retry after listing backups", flush=True)
            yield page
            if failures:
                return


def validate_ranks(rows, retailer):
    if retailer != "casas_bahia" or not enabled():
        return
    line = product_line().lower()
    seen = set()
    ranks = {"main": set(), "bsr": set()}
    for row in rows:
        url = normalized_product_url(row.get("product_url"))
        if not url or url in seen:
            raise RuntimeError(f"casas_{line}_missing_or_duplicate_product_url")
        seen.add(url)
        ranked = False
        for run_id, values in ranks.items():
            value = row.get(run_id + "_rank")
            if value in ("", None):
                continue
            token = str(value).strip()
            if not token.isascii() or not token.isdigit() or int(token) in values:
                raise RuntimeError(f"casas_{line}_invalid_or_duplicate_{run_id}_rank")
            values.add(int(token))
            ranked = True
        if not ranked:
            raise RuntimeError(f"casas_{line}_unranked_product")
    for run_id, values in ranks.items():
        expected = set(range(1, target(run_id) + 1))
        if values != expected:
            raise RuntimeError(f"casas_{line}_{run_id}_rank_gap count={len(values)}/{len(expected)} "
                               f"missing={sorted(expected - values)} unexpected={sorted(values - expected)}")
