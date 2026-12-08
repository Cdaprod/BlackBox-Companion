# Draft PR #2 release gate

**Do not merge or enable this feature from the native visualization track.** Main-track owner will reconcile the latest milestones and uncommitted shared files.

At ecf276a the Mac native application build/link passed (40.69 s); all six standalone Swift suites (45 assertions) and five Python scoped inspection suites executed successfully. The subsequent hardening increment adds a single shared SQLite query-budget context for both endpoints, excludes browser-only direct jobs, caps oversized stored payloads, combines layer aggregation, and adds budget/cleanup and historical wire tests. Validate its own HEAD before acceptance.

From an isolated checkout (no app launch, no original Photos media, no production config):

    python3 -m tests.test_native_intelligence_inspection
    python3 agents/apple/Tests/run_intelligence_checks.py
    swift build --package-path agents/apple --jobs 1

These tests use temporary synthetic SQLite or Foundation-only data. Full HTTP integration tests require the project's bridge dependencies; the Mac's system Python lacks FastAPI, pytest, httpx, Pillow and Pydantic. Do not install dependencies into production for this test. Run full bridge regressions in a separately provisioned test environment. Verify budget and response sizes on a catalog-scale synthetic fixture, then review own-agent capability and production query cost before enabling. Existing Swift concurrency warnings, actual runtime residency/memory and truly committed-vector throughput remain open; historical timings are measured but not current telemetry. No merge, installation, live service restart or production database changes.
