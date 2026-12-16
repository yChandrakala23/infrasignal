# KPPP: what is still pending, and where it plugs in

Nothing below was invented. The real KPPP tender packages and BOQs are still to come from the team member who is collecting them.

| Pending item | Where it goes when it arrives | What already works without it |
|---|---|---|
| KPPP tender list exports (CSV / XLS / HTML) | Government monitoring > **KPPP tenders & BOQ** > import, or `POST /api/gov/kppp/import` | Column recognition for KPPP's own headers, tested with KPPP-shaped files |
| BOQ workbooks (`.xls` / `.xlsx`, or PDF) per tender | Attach to the tender page, or `POST /api/gov/kppp/tenders/{id}/boq` | Header detection, quantity x rate checks and totals, tested on built workbooks (`tests/test_kppp.py`, `tests/test_boq.py`) |
| Award / contract documents | Government monitoring > **Documents** > Upload | Document extraction and matching pipeline; officer review keeps wrong matches off the public pages |
| A KPPP data feed (CeG partner API or a mirror) | Set `KPPP_FEED_URL` (and `KPPP_API_KEY` if needed), then an admin runs the sync | Feed readers for JSON and CSV; a CAPTCHA page is refused |

What exists today from KPPP: one tender notice PDF, one corrigendum PDF and four tender documents in `.doc` format (BBMP Kengeri packages). They were run through the document pipeline; the result (including the fields that were extracted wrongly) is in `docs/final_integration/TESTING_REPORT.md`. They are **not** BOQs and no BOQ figure in the application comes from them.

When the real packages arrive: import the tender list, attach each BOQ, open the tender page and read the "checks" block before trusting any total; then run **Matching review** so an officer can accept or reject the tender-to-work links.
