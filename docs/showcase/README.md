# README showcase — owner media only

The root README is a product page, not a changelog. The order in [readme-manifest.json](readme-manifest.json) is the canonical visual story: Discoveries, Media Library, full-source cards, interval inspector, semantic search, related recordings, narrative candidates, comparison, metadata inspector, native Library Agent, portfolio, composition, stock preparation. See the [card system catalog](CARD-SYSTEM.md) for what each view demonstrates. Embed only populated slots, in manifest order. Historical images are deliberately dated; they cannot satisfy current-build acceptance.

## Capture and approve on the owner's machine

1. Use the actual authorized Companion UI against the owner's existing library/account. Do not seed the app, use a test clip, replay mocked API data, regenerate footage, or rerun indexing to obtain a screenshot. Never use a screenshot of the GitHub README itself.
2. Capture actual desktop (approximately 1440px wide), native macOS window, or mobile (390px CSS width at native DPR) as appropriate. Show populated cards, meaningful thumbnails, readable contextual metadata, real controls, and the relevant UI state. Wait for visible images to finish loading; exclude blank/pending/error cards. For an inspector distinguish sampled frames from continuous video. For composition show real source selections; do not imply final output was rendered.
3. Review locally before any public commit. Exclude sensitive people/scenes, identifiable private information, account credentials, tokens, URLs with secrets, internal identifiers and unrelated windows. Use only owner-approved media and data for public release. Crop browser chrome or redact private details without inventing UI or data. Do not copy originals, raw vectors, production databases, browser profiles or cookies into GitHub.
4. Save the approved PNG as `docs/showcase/readme/<slot-id>.png`. Set the slot's path, status to `current`, source to `owner-library` or `owner-portfolio`, captured date (YYYY-MM-DD), `approved: true`, `capture_revision` to the full commit SHA of the source actually running, and `blob` to the output of `git hash-object <image-path>`. If the running source is dirty or not committed, do not label it current until a reproducible revision is available. Record the date in the adjacent README caption and replace the relevant historical image. Embed in manifest order.
5. Run `python3 tools/showcase/check_readme.py --strict --output /tmp/companion-readme-preview` from the repository. Open the generated index.html and inspect it at desktop and phone widths. Commit only the approved image(s), manifest and README together on a review branch.

## Guided Mac capture (no browser credentials required)

The helper uses the macOS interactive screen/region picker. Sign into your real app normally, navigate to the requested view, and select the window or region yourself. It never reads cookies, logs in, invokes inference or uploads anything. Keep the review checkout separate from the active runtime checkout. This can capture the native Swift app as well as a browser window or a responsive mobile viewport.

From the dedicated draft branch checkout:

```sh
python3 tools/showcase/capture_owner_showcase.py capture \
  --source ~/Projects/BlackBox-Companion \
  --stage ~/CompanionShowcasePrivate/2026-12-08
```

By default only missing, historical or source-invalidated slots are captured. Use `--slot 03-interval-mobile` (repeatable) to restrict refresh, or `--force` to refresh unchanged views for data-only changes. The private directory is created mode 700; images/receipts stay local. The generated review.html is a private contact sheet. A dirty relevant runtime source is explicitly recorded and cannot be promoted as current. Recapture after commissioning a committed revision. This helper does not verify which revision is actually deployed; the operator must verify that separately, including the installed Swift executable and served dashboard.

After reviewing the image(s), create a private JSON file mapping selected slot IDs to accurate plain-text captions (distinguish sampled evidence from actual playback). In a review branch that contains the actual running revision, run:

```sh
python3 tools/showcase/capture_owner_showcase.py promote \
  --stage ~/CompanionShowcasePrivate/2026-12-08 \
  --slot 03-interval-mobile \
  --captions ~/CompanionShowcasePrivate/captions.json \
  --approve-public --attest-running-revision
```

Repeat `--slot` for each approved capture. The helper validates the capture receipt, image hash, clean relevant source, revision ancestry and source drift before copying the selected PNGs into the publication checkout, then updates the corresponding README marker and manifest. It neither commits nor pushes. Review the working-tree diff and run strict validation before publishing. Do not attest a running revision solely from Git HEAD.

## Incremental screenshot regeneration

Each screenshot has its own content-addressed dependency set. Documentation-only changes preserve existing images. A portfolio renderer change invalidates portfolio and comparison, not unrelated library tiles. Shared styling, navigation, unclassified code and unknown modules conservatively invalidate shared consumers. The monolithic dashboard has reviewed renderer boundaries; CSS and unclassified markup/event wiring remain shared. Missing or overlapping boundaries fail broad rather than silently missing a change.

Run `python3 tools/showcase/source_fingerprint.py --source ~/Projects/BlackBox-Companion --output /tmp/companion-refresh-plan.json` to compute capture/reuse lists, reasons and hashes. The capture helper consumes this same plan by default. Unchanged images retain their original bytes, date and approval. Promotion records the per-slot source fingerprint and component hashes, and validates them against the committed revision and relevant working-tree content. The local operator still verifies the actual running build, captures real media and reviews before promotion. CI publishes the refresh plan; it cannot operate the authenticated Mac GUI or publish private media automatically.

## Opt-in local browser rendering

The browser renderer can regenerate only invalidated web views from owner-prepared signed-in Chromium tabs using Playwright and a loopback-only CDP endpoint. Use a dedicated private browser profile with debugging exposed only on localhost; do not enable debugging on a normal profile with unrelated accounts. The tool never navigates, clicks, logs in, accesses credentials, or pushes. Prepare the relevant actual application views and create a private mode-600 JSON recipe outside both checkouts. Each slot has the exact already-open tab URL, a unique element selector, a descendant readiness selector and a positive minimum loaded image count (zero is reserved for the canvas grid). This is a private configuration, not example media or a checked-in owner URL.

```sh
python3 tools/showcase/capture_browser_showcase.py \
  --source ~/Projects/BlackBox-Companion \
  --stage ~/CompanionShowcasePrivate/next-refresh \
  --recipe ~/CompanionShowcasePrivate/browser-recipe.json \
  --approve-local-capture
```

Requires Playwright in the local Python environment and an explicitly enabled loopback Chromium CDP session. No secrets are passed to CI. Only stale slots are rendered unless forced; missing/unready tabs report blocked. The native Swift app uses the interactive capture path. The running revision still requires operator attestation before promotion. This is a local executable capture step, not a commissioned unattended GUI service.

## CI contract

GitHub-hosted CI never authenticates to Companion or Photos, downloads personal originals, starts inference, or captures fake production UI. It validates embedded PNG paths, exact order, blob integrity, capture metadata and relative README links, then builds a standalone HTML contact sheet with the already-published images. It reports missing and historical slots and flags current screenshots whose relevant source has changed. Strict mode requires every slot to be current, explicitly approved and matched to a source revision with no relevant drift. It is required by the showcase workflow on non-draft PRs that affect this surface; manual strict execution is also available. The draft may report incomplete slots without representing them as finished.

The CI gate checks declared provenance and file integrity; it cannot prove visual quality or whether a human's provenance statement is true. Human review remains required. Synthetic regression screenshots belong in temporary test outputs, never the README manifest. No unattended publication or automatic owner-library capture is enabled.

The original prototype screenshots and older showcase assets are retained for historical documentation, not the product hero. The existing desktop suggested-interval capture contains pending thumbnails and is intentionally not promoted. The related-recordings image is not promoted pending privacy and visual review.
