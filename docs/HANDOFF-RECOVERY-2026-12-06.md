# Handoff recovery checkpoint — 2026-12-06

Project: `Cdaprod/BlackBox-Companion`; exact native checkout: `~/Documents/Codex/2026-12-02/in-the-repo-cdaprod-blackbox-companion`.

## Resumed implementation

- Recovered Codex's final context following commit `45ff098`: on-device Speech adapter, source-bound transcript retrieval, narrative opportunities and composition caption proposals.
- Preserved the uncommitted HTML, production API, render executor, three PNG previews, regression tests and two transcription source files.
- `bridge/transcription.py` rejects captions from transcript revisions different from the pinned composition source; synthetic regression covers this guard.
- `bridge/Dockerfile` packages all bridge Python modules, including render/derivative/transcription modules, rather than an obsolete explicit list.
- No personal Photos, source audio, publishing, rights grant or cloud transcription operations were performed.

## Verified engineering gates

- Local Python 3.13 virtual environment repaired with Pillow 12.3.0; `PLAYWRIGHT_BROWSERS_PATH=/Users/davidcannan/Library/Caches/ms-playwright` supplied to isolated Handoff workers.
- `pytest -q`: 260 passed and 172 subtests passed (4 deprecation warnings).
- Swift 6.2.4 `swiftc -typecheck -sdk /Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX26.2.sdk agents/apple/Tools/Transcribe.swift`: passed.
- `git diff --check`: passed.
- Host's `/opt/homebrew/bin/docker-compose` discovered; Docker container currently healthy prior to release.

## Authority boundary and remaining commissioning

- On-device Speech execution remains separately authorized and default-denied; the macOS Swift adapter cannot execute inside the Linux bridge container.
- Production audio-analysis source resolver and grant broker are **not yet installed**. Do not claim actual personal-audio transcription is commissioned.
- Live render permission and source resolver also remain independent from HTTP confirmation.
- Persisted Handoff checkpoint endpoint currently returns `Checkpoint exceeds size limit` even for short notes; this tracked in-repo checkpoint provides continuity meanwhile.
- Do not overwrite unrelated local work, attach unverified speech to assets, enable cloud recognition, grant Photos access, or publish clips without independent operator authorization.


## V03 — media card continuity and owner-media showcase

- Replaced serialized lazy media requests with a maximum of three concurrent card loads.
- Reused source frames in a bounded, in-memory, source-revision-keyed cache; deduplicated in-flight requests, rate-limited native preview creation and scheduled bounded retries without a long-blocking queue.
- Preserved existing card DOM, preview images and context when related-recording and interval-suggestion query results are unchanged. Direct native browser regression confirmed a loaded four-frame suggestion remains loaded after leaving Assets and returning.
- Removed global storyboard cleanup that erased previews belonging to other cards.
- Introduced compact descriptions with expandable original evidence, improved mobile card widths, scroll snapping, portrait-aware visuals, and a diverse selection order based on distinct source assets and review topics.
- Authenticated local browser tests checked mobile/desktop widths 320/375/390/430/768/1440 without page-level horizontal overflow or JavaScript exceptions. Running library had 12 suggested intervals and 13 related groups.
- The README now intentionally embeds three screenshots of authentic, owner-approved private library material (desktop and mobile). No authentication tokens, service config, account credentials or media originals were added.
- Regression evidence: 260 Python tests and 172 subtests; six Node contract suites including 12 new preview lifecycle checks. Existing production source resolver, inline original-media streaming and audio-analysis grants remain separately commissioned/default-denied.
