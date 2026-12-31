"""Casas TV form readiness from the SeleniumBase Chrome lab route."""
import time

INPUT = 'header input[data-qa="header-search-input"]'
SUBMIT = 'header button[data-qa="header-search-submit"]'
READY = """() => {
    if (/access denied|acesso negado|ops! algo deu errado|robot or human/i.test(
        document.title + ' ' + (document.body?.innerText || '').slice(0, 500))) return true;
    if (location.pathname.replace(/\\/$/, '') !== '/tv/b') return false;
    const node = document.getElementById('__NEXT_DATA__');
    try {
        const p = JSON.parse(node.textContent).props;
        return !!(p.pageProps?.initialState || p.initialState)?.search?.results?.products?.length;
    } catch (_) { return false; }
}"""


def wait_for_result(evaluate):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if evaluate('(' + READY + ')()'):
            break
        time.sleep(.25)
