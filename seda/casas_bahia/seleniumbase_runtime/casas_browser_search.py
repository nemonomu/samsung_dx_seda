"""Casas search form readiness from the SeleniumBase Chrome lab route."""
import json
import time

INPUT = 'header input[data-qa="header-search-input"]'
SUBMIT = 'header button[data-qa="header-search-submit"]'
READY = """(paths) => {
    if (/access denied|acesso negado|ops! algo deu errado|robot or human/i.test(
        document.title + ' ' + (document.body?.innerText || '').slice(0, 500))) return true;
    if (!paths.includes(decodeURIComponent(location.pathname).replace(/\\/$/, ''))) return false;
    const node = document.getElementById('__NEXT_DATA__');
    try {
        const p = JSON.parse(node.textContent).props;
        return !!(p.pageProps?.initialState || p.initialState)?.search?.results?.products?.length;
    } catch (_) { return false; }
}"""


def wait_for_result(evaluate, slugs):
    paths = json.dumps([f"/{slug}/b" for slug in slugs])
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if evaluate('(' + READY + ')(' + paths + ')'):
            break
        time.sleep(.25)
