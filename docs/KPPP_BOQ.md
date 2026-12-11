# KPPP tenders and Bills of Quantities (BOQ)

KPPP is the Karnataka Public Procurement Portal (https://kppp.karnataka.gov.in). BBMP/GBA road works are tendered there. Each tender
has a notice (NIT) and a **Bill of Quantities**: the list of items, with quantity, unit, rate and amount, that the estimate is built from.

## What KPPP allows, and what InfraSignal does

KPPP has **no public, documented API**, and its *Search Tenders* page asks for a **CAPTCHA**. InfraSignal never bypasses a CAPTCHA
and never automates a page that shows one. Tender data therefore comes in by one of three routes. All of them write to the same
`tenders`, `documents` and `boq_items` tables and keep the source.

| Route | Who does what | Endpoint |
|---|---|---|
| **1. Export file** | An officer searches KPPP in a browser and saves the result list (CSV, XLS, XLSX, or the page saved as HTML). KPPP's column names (Tender Number, Tender Title, Department Name, ECV, NIT Published Date, Bid Submission End Date, Tender Status, ...) are recognised. Title lines above the table are skipped. | `POST /api/gov/kppp/import` |
| **2. Data feed** | When access to an official feed is granted (for example CeG's partner API, or a published mirror of KPPP data), set `KPPP_FEED_URL` and, if needed, `KPPP_API_KEY`. An admin runs the sync. JSON (a list, or a list inside `data` / `content` / `items` / ...) and CSV are read; camelCase field names such as `tenderNumber` are matched like CSV headers. A web page answer (for example a CAPTCHA page) is refused. The same JSON can also be uploaded as a file. | `POST /api/gov/kppp/sync` (admin), `POST /api/gov/kppp/feed/upload` |
| **3. BOQ file** | The BOQ downloaded from a tender's KPPP page (usually `.xls` / `.xlsx`, sometimes a PDF) is attached to that tender. | `POST /api/gov/kppp/tenders/{id}/boq` |

Nothing is fetched from KPPP unless `KPPP_FEED_URL` is set. Only that URL is ever requested.

KPPP's *Category* column holds the procurement type (WORKS / GOODS / SERVICES). It is kept in the source record as *Procurement Type*. The
road-work category (resurfacing, pothole repair, ...) is derived from the title as for every other tender.

## BOQ reading and checks

* **Spreadsheets** are read cell by cell (`boq.extract_boq_sheet`), so there is no table detection to go wrong. The header row is found
  anywhere in the first 60 rows, because KPPP BOQs put the work name, tender number and bidder fields above the table. Recognised
  headers include *Sl. No.*, *Item Description*, *Quantity*, *Units*, *Estimated Rate* and *TOTAL AMOUNT Without Taxes*. The *Amount in
  Words* column is ignored, and so is the `1 2 3 4 5 ...` row that numbers the columns. Each sheet counts as a "page".
* **Formulas**: amounts are read from the values Excel saved with the file. A file saved by a program that does not compute formulas
  has no such values. Its amounts are then reported as *not read* and a warning says to open and save it in Excel or LibreOffice.
* **PDF BOQs** use the existing PDF table reader.
* Every item is checked: `quantity x rate = amount`. Sub-totals and the grand total are checked against the items. A difference is
  flagged with both numbers and is never corrected silently. Officers review and correct items with the existing endpoints
  (`GET /api/gov/documents/{id}/boq`, `PATCH /api/gov/boq-items/{id}`).

## BOQ vs tender

`GET /api/gov/kppp/tenders/{id}` returns, for each attached BOQ:

* `boq_total`: the printed grand total, or the sum of the item amounts when there is no total row (`boq_total_basis` says which).
* `estimated_value` and `awarded_value` of the tender.
* `status`: `consistent` when the BOQ total is within `KPPP_BOQ_TOLERANCE` (2% by default) of the estimated value, `differs`
  otherwise, or `cannot_compare`.
* `difference`, `difference_pct`, `award_vs_boq_pct`.

GST and contingencies are often added after the BOQ, so `differs` is a question for a reviewer, not proof of a problem.

When the tender is linked to exactly one road work by an exact identifier or an officer's verification, the BOQ document is linked to
that work too, so it appears on the work's profile (*BOQ: Document on file*).

## Other endpoints

* `GET /api/gov/kppp/status`: whether a feed is configured, how many KPPP tenders and attached BOQs there are.
* `GET /api/gov/kppp/tenders?q=&only=with_boq|without_boq&page=`: KPPP tenders with their BOQ count.

## Tests

`backend/tests/test_kppp.py` builds KPPP-shaped BOQ workbooks and tender exports. It covers header detection, the column-number row,
mismatches, formulas without saved values, feed parsing, refusing an HTML/CAPTCHA page, the sync with a mocked server (only the
configured URL, key sent), duplicate BOQ uploads, and the BOQ vs estimate check.
