# Casas Bahia delivery translation and evidence

## Scope (2026-12-12)

`codex/retailer-collection-watchdog` records freight evidence without changing
request order, retries, timeouts, delivery-option admission or row merge rules.
Listing code and modes are unchanged: standard BAT default is Mode 3; Python's
unset default is Mode 1 (`rest_legacy`). No database migration or historical
UPDATE is included.

Delivery translation handles `amanhã`/`amanha`, weekdays in either comma-separated
position, partially translated `Normal by ...` text, the `Desculpe! ...` region
message, and `Timeout ao chamar Api de Frete Logístico.`. Normal English dates are
idempotent. Timeout text becomes `Timeout while calling the shipping API.`;
the existing collection decision is preserved. Its evidence classification is
`technical_error`, not a verified delivery-unavailable determination.

## Files

- `<run_root>/detail/trace/freight_evidence_<pid>.jsonl`: append-only events from
  each process. Records include UTC timestamps, run-folder date when available,
  product line, configured listing mode, and collection receipt ID when available.
- `<run_root>/detail/trace/freight_evidence.zip`: snapshot of those JSONL files,
  refreshed after delivery-backfilled and final CSV publication. A process that
  stops earlier can leave JSONL without a ZIP. Concurrent active processes can
  append after a bundle snapshot; the JSONL files are authoritative.

These are **detail** diagnostics, not the existing main/BSR listing ZIPs, which
are generated before freight collection. The existing run-root S3 sync includes
these files; no new upload, message, API request or browser navigation is added.

Default enabled. `SEDA_CASAS_BAHIA_FREIGHT_EVIDENCE=0` disables the new evidence
without changing collection. Failures are swallowed with a once-per-process
safe warning. Environment files and credential values are never read by the
evidence module.

## Records and interpretation

`response` records observe direct requests/curl, the selected ZenRows freight XHR,
CDP fetch, or native page XHR. They retain only explicitly allowlisted freight
fields, not the entire HTTP/proxy response. Original Unicode strings are retained:

- Response SKU/seller IDs, requested SKU/seller/ZIP, HTTP status and attempt.
  An unavailable status or identity stays unknown. Identity comparisons are
  diagnostic only; they do not add admission guards.
- Options include JSON location, `name`, `formattedDeadlineDelivery`,
  `deliveryDateDetailed`, `deadline`, `description`, `deliveryDate`, `initialText`,
  `unitTime`, and option ID where present. Incomplete and ignored options are
  distinguished from normal delivery and pickup.
- `selected_deadline_field` and `selected_deadline_raw` follow the existing
  truthy fallback order. `delivery_value_source` distinguishes options,
  `error.message`, pickup-only default, and no value.
- `error_message_raw`, parsed delivery and translation **preview**. Preview is
  not a claim that the value was admitted or written. Unknown fields, headers,
  cookies and full URLs are excluded. Credential/URL-like text inside allowed
  strings is replaced with an explicit redaction marker.

Direct requests record their existing API-return decision as
`collection_accepted`. CDP/native responses are observations (`null`); use their
linked `application` event to determine whether the existing merge logic applied
the result. That event retains the request ID, SKU/seller and before/after values.
For CDP errors the evidence sees the full original error JSON, while the existing
200-character collection input remains unchanged. Thus a complete error in the
log need not have been accepted by the existing collector.

`csv_written` reads back a successfully written CSV. It records the actual saved
delivery, source-row delivery, SKU/seller when available and filename. Match it
to response/application events within the run using SKU, seller and event time;
it does not invent a request ID when a later process only has CSV input. A final
CSV record is not a database read-back claim. The DB loader and schema are
unchanged, and diagnostic columns are never added to CSV or DB output.

Missing, redacted, invalid-JSON, or unavailable response evidence must not be
reported as verification of the original field. New logs do not reconstruct
historical API bodies.

## Offline verification

`tests/test_casas_freight_evidence.py` covers original field selection, alternative
fields, unknown/mismatching identity, ignored/incomplete options, raw error text,
redaction, disabled logging, disk failure, CDP/native/direct/ZenRows paths,
unchanged request count, actual CSV output, ZIP contents and DB value conversion.
Existing freight timing, postal-code, final-output/DB, and mode regressions must
also pass. No live collection or production DB operation is needed for these
tests.
