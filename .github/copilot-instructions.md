# TRACE-TEL Engineering & Forensic Rules

- Architecture: preserve the local, offline-first FastAPI and React/TypeScript architecture. Do not add external cloud APIs, mapping tile requests, or external LLM calls.
- Evidence integrity: never modify or overwrite uploaded source files. Keep SHA-256 provenance, source file IDs, source row numbers, and original raw values alongside normalized values.
- Ingestion: inspect existing ingestion helpers before changing them. Scan up to the first 25 CSV/XLSX rows for a credible telecom header; skip metadata preambles, and do not silently accept ambiguous mappings.
- IPDR: validate addresses with Python's `ipaddress` module and support both IPv4 and IPv6. Preserve valid source/destination ports in the inclusive 0–65535 range.
- Tower data: represent cell-site and sector locations as approximate coverage references, not device GPS. Keep sector azimuth and beamwidth where available, and qualify rapid handovers as possible network behavior rather than physical travel.
- Privacy: use synthetic data for tests and demos. Do not add real subscriber, device, or location records to the repository.
- API and UI: keep analytics case-scoped, access-controlled, audited, and source-linked. Follow the existing Tactical Dark component styling and reusable API/types.
- Validation: add focused regression tests for changed behavior, run the relevant backend tests and frontend production build, and report any environment-related failures explicitly.
