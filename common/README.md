# Common deal components

`deal_common` owns the category-independent models, HTTP/rate-limit layer, retailer parsers, equivalence grouping, and read-only FastAPI/Jinja storefront runtime shared across `catalogs/`. It must never import any catalog package (enforced by `common/tests/test_repo_invariants.py`).

Install from the repository root with `pip install -e '.[dev]'` and run `.venv/bin/python scripts/check.py common/tests -q`.
