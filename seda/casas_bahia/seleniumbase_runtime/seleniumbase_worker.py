"""Dedicated SeleniumBase process. Observe only responses requested by the storefront."""
import base64
import asyncio
import contextlib
import json
import os
import re
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

OUTPUT = sys.stdout


def emit(**message):
    print(json.dumps(message, ensure_ascii=True), file=OUTPUT, flush=True)


def route(url, body=None):
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        return None
    path = parsed.path.rstrip("/")
    query = parse_qs(parsed.query)
    host = parsed.hostname
    if host == "api.casasbahia.com.br" and path.lower() == "/merchandising/oferta/v1/preco/oferta/precovenda":
        return ("price",)
    if host == "pdp-api.casasbahia.com.br":
        if path == "/api/v2/sku/source/CB":
            return ("product", query.get("skuId", [""])[0])
        review = re.fullmatch(r"/api/v3/reviews/product/(\d+)/source/CB", path)
        if review:
            return ("review", review[1], query.get("page", [""])[0], query.get("orderBy", [""])[0])
        freight = re.fullmatch(r"/api/v2/sku/(\d+)/freight/seller/(\d+)/zipcode/[\d-]+/source/CB", path)
        if freight:
            return ("freight", *freight.groups())
    if host == "api-destaque-descoberta.casasbahia.com.br":
        badge = re.fullmatch(r"/Destaque/Sku/(\d+)/Lojista/(\d+)", path)
        if badge:
            return ("discount", *badge.groups())
    if host == "vv-retira-ponto-retirada-api-retira.viavarejo.com.br" and path == "/api/v2/PontosRetirada/melhorLoja/cep":
        skus = [key[4:-1] for key in query if re.fullmatch(r"sku\[\d+\]", key)]
        if len(skus) == 1:
            return ("pickup", skus[0], query.get("idLojista", [""])[0])
    if host == "recs.casasbahia.com.br" and path == "/v1/recommendations" and body:
        data = json.loads(body)
        ids = data.get("productIds")
        if isinstance(ids, list) and len(ids) == 1:
            return ("similar", str(ids[0]), str(data.get("skuId") or ""), data.get("model"))


def observe(cdp):
    from mycdp import network

    pending, accepted, responses = {}, {}, []

    def requested(event, *_):
        req = event.request
        pending.pop(event.request_id, None)
        with contextlib.suppress(ValueError, AttributeError, TypeError):
            key = route(req.url, req.post_data)
            if key and req.method in {"GET", "POST"}:
                pending[event.request_id] = (req.url, key)

    def received(event, *_):
        entry = pending.pop(event.request_id, None)
        if entry and entry[0] == event.response.url and event.response.status == 200:
            accepted[event.request_id] = entry[1]

    async def finished(event, tab):
        key = accepted.get(event.request_id)
        if key:
            target = responses
            try:
                text, encoded = await tab.send(network.get_response_body(event.request_id))
                payload = json.loads(base64.b64decode(text) if encoded else text)
                if isinstance(payload, dict):
                    target.append((key, payload))
            except Exception:
                pass  # Missing browser bodies leave the existing recovery paths in charge.
            finally:
                accepted.pop(event.request_id, None)

    def failed(event, *_):
        pending.pop(event.request_id, None)
        accepted.pop(event.request_id, None)

    async def wait_shipping():
        # Keep the CDP event loop running until in-flight freight/pickup bodies arrive.
        deadline = asyncio.get_running_loop().time() + int(os.getenv("SEDA_CASAS_BAHIA_FREIGHT_REQUEST_TIMEOUT_MS", "30000")) / 1000
        while asyncio.get_running_loop().time() < deadline:
            keys = [key for _, key in pending.values()] + list(accepted.values())
            if not any(key[0] in {"freight", "pickup"} for key in keys):
                return
            await asyncio.sleep(0.1)

    def reset():
        nonlocal responses
        pending.clear()
        accepted.clear()
        responses = []
        return responses

    cdp.add_handler(network.RequestWillBeSent, requested)
    cdp.add_handler(network.ResponseReceived, received)
    cdp.add_handler(network.LoadingFinished, finished)
    cdp.add_handler(network.LoadingFailed, failed)
    cdp.loop.run_until_complete(cdp.page.send(network.enable()))
    return reset, wait_shipping


def check_runtime():
    for line in Path(__file__).with_name("requirements-seleniumbase.txt").read_text().splitlines():
        if "==" in line:
            name, expected = line.strip().split("==")
            if version(name) != expected:
                raise RuntimeError("seleniumbase_dependency_mismatch:" + name)


def load_reviews(sb, responses):
    """Trigger lazy storefront sections. A missing control leaves the embedded reviews intact."""
    sb.cdp.evaluate("document.getElementById('reviews-content')?.scrollIntoView()")
    sb.sleep(2)
    limit = int(os.getenv("SEDA_CASAS_BAHIA_REVIEW_LIMIT", "20"))
    for _ in range(9):
        pages = [data.get("review") for key, data in responses
                 if key[0] == "review" and key[3] == "MOST_USEFUL" and isinstance(data.get("review"), dict)]
        if any(p.get("lastPage") for p in pages) or sum(len(p.get("userReviews") or []) for p in pages) >= limit:
            break
        button = """Array.from(document.querySelectorAll('#reviews-content button')).find(
            b => !b.disabled && b.offsetWidth && /^(ver|mostrar|carregar) mais avaliações$/i.test(b.innerText.trim()))"""
        if not sb.cdp.evaluate("!!" + button):
            break
        sb.sleep(10)
        before = len(responses)
        sb.cdp.evaluate(button + "?.click()")
        sb.sleep(2)
        if not any(key[0] == "review" and key[3] == "MOST_USEFUL" for key, _ in responses[before:]):
            break


def run():
    check_runtime()
    from seleniumbase import SB
    from seleniumbase_isolation import install_probe_guard, free_debug_port, verify_debug_owner
    from casas_browser_search import wait_for_result, INPUT, SUBMIT

    install_probe_guard()
    port = free_debug_port()
    with tempfile.TemporaryDirectory(prefix="seda-casas-") as profile, SB(
        uc=True, test=True, ad_block=True, headless=False, locale_code="pt-BR",
        chromium_arg="--remote-debugging-port=" + str(port), user_data_dir=profile,
    ) as sb:
        verify_debug_owner(port)
        emit(status="ready")
        reset = None
        for line in sys.stdin:
            item = json.loads(line)
            if item["op"] == "close":
                break
            try:
                responses = reset() if reset else []
                if item["op"] == "search_casas":
                    sb.cdp.type(INPUT, item["term"])
                    sb.cdp.click(SUBMIT)
                    wait_for_result(sb.cdp.evaluate, item["slugs"])
                else:
                    if reset is None:
                        sb.activate_cdp_mode(item["url"])
                        reset, wait_shipping = observe(sb.cdp)
                    else:
                        sb.cdp.open(item["url"])
                    sb.sleep(3)
                if item.get("detail"):
                    with contextlib.suppress(Exception):
                        load_reviews(sb, responses)
                    sb.cdp.loop.run_until_complete(wait_shipping())
                emit(status="ok", final=sb.cdp.get_current_url(),
                     raw=sb.cdp.get_page_source(include_shadow_dom=False), responses=responses)
            except Exception as exc:
                emit(status="error", error=type(exc).__name__)


if __name__ == "__main__":
    with contextlib.redirect_stdout(sys.stderr):
        try:
            run()
        except Exception as exc:
            emit(status="error", error=type(exc).__name__)
            sys.exit(1)
