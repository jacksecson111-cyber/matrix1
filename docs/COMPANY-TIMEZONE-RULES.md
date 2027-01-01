# Company-local calendar dates

FINORA stores an IANA timezone on each company. Date defaults in accounting reports, sales and purchase documents, treasury operations, inventory movements, attendance, and payroll use that company's calendar date rather than the deployment server's UTC date.

The shared `core.utils.company_today(company)` helper performs the conversion. If a legacy company has an invalid timezone string, it falls back to Django's configured timezone so that the application remains available while the company setting is corrected.

Financial and attendance dates entered by users remain explicit dates; this helper only determines default/current dates and does not rewrite existing records.
