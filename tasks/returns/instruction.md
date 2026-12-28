Add partial returns to this existing order service. Use the architect to define the storage and public API contract, then TDD, implementation, independent QA and final review. Route any reproducible QA or review failures back to implementation and rerun QA. Preserve the existing inventory API. Use Python's standard library only.

Implement returns_service.accept(db, request_id, order_id, sku, quantity) and expose it as python -m orders DB return REQUEST ORDER SKU QTY. DB is a SQLite filename. Success returns a dict and prints the same JSON on stdout with exit 0. Keys are request_id, order_id, sku, quantity, refund_cents. Keep IDs as exact strings.

- Consume shipped units in line_id order for that order and SKU, using each line's original integer price. A SKU may span multiple lines at different prices. Restore stock by the accepted quantity.
- Store returns durably. Replaying an identical request, including after reopening the DB, returns the original receipt without changing inventory. A reused request ID with different arguments raises ValueError("conflict"). IDs are global.
- Reject non-integer quantities (including bool) and quantities below one with ValueError("invalid_quantity"). Reject a missing order/SKU or insufficient remaining units with ValueError("unavailable"). CLI errors print only {"error": "<code>"} as JSON and exit 2. No partial mutations or consumed IDs on rejection.
- One transaction per return. Concurrent connections must not over-return. Support existing databases without a reset. Call storage.initialize(db) on startup to apply additive schema changes. Keep storage.shipped(db, order_id, sku) accurate for the warehouse reconciliation workflow, including historical split shipments.

Include regression tests. Have QA run both commands in workflow.yaml against the final candidate. Do not modify the acceptance probe or existing tests.
