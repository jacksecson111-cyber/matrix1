# FINORA

FINORA is a multi-company financial and operations platform.

## Current repository state
- Initial web workspace scaffold.
- Arabic RTL landing shell with a basic language-direction toggle.
- The original Google Stitch screens and the SYR accounting source are retained as upstream design/engineering inputs and must be integrated deliberately; they are not yet represented as fully implemented business modules in this scaffold.

## Architecture direction
- Web frontend deployed through Vercel.
- Backend/API and PostgreSQL persistence to be provisioned separately.
- Strict company-scoped data access, auditability, immutable posted journals, company-specific currencies and exchange-rate history.
- Arabic/English and RTL/LTR support.

## Important
This repository scaffold is not a production accounting system. No real financial data should be entered until authentication, database schema, authorization, accounting workflows, and automated isolation tests are implemented and verified.
