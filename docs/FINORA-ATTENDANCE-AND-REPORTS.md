# FINORA — Attendance and reporting

## Monthly attendance
- Monthly attendance is scoped to the selected company.
- A shift can be assigned to an employee and is snapshotted when an attendance draft is created.
- Confirmation calculates lateness after the configured grace period and overtime after the scheduled end.
- Confirmed metrics are summarized separately from drafts.
- Overnight shifts are intentionally rejected until cross-midnight rules are implemented and tested.

## Sales and purchase reports
- Reports filter invoices by issue date and payments by payment date.
- Currency totals are kept separate; different currencies are never added into one misleading grand total.
- Excel export contains currency summary, invoices, and payments on separate worksheets.
- Word export contains the same three report sections.
- Exports enforce the same company membership scope as the report screen.

## Data handling
- Export endpoints are read-only and do not create or alter accounting records.
- Draft and finalized notes remain governed by their existing explicit finalization workflow.
