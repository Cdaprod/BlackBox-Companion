<!-- cdaprod:branding:start -->
<p align="center">
  <img src="https://raw.githubusercontent.com/Cdaprod/Cdaprod/main/assets/branding/logo.svg#gh-light-mode-only" alt="Cdaprod/" width="80%">
  <img src="https://raw.githubusercontent.com/Cdaprod/Cdaprod/main/assets/branding/logo-dark.svg#gh-dark-mode-only" alt="Cdaprod/" width="80%">
</p>
<!-- cdaprod:branding:end -->

# BlackBox Companion — Portable Creator Dashboard

**Open the installed application:** double-click [Open Companion.command](Open%20Companion.command).
See the [operating guide](docs/USING-COMPANION.md) for the shared engine, both interfaces, automatic processing and recovery.

![Standalone desktop dashboard](dashboard-preview-desktop.png)

![Dashboard with batch queue](dashboard-preview-with-clip.png)

![Desktop portfolio showing 59 submitted videos, $2,808.56 lifetime earnings, and submitted video thumbnails with metadata](portfolio-preview-account-desktop.png)

![Responsive phone portfolio showing 59 submitted videos and $2,808.56 lifetime earnings](portfolio-preview-account-example.png)

*Live portfolio example captured December 2, 2026. Account totals and video metadata are a dated snapshot.*

Your Swift agent handles native media access. Your Python perception service handles inference. Your bridge coordinates execution, persistence and retrieval. The user-facing application delivers the resulting intelligence.

## Why I'm building this library

I've recorded so many moments that even I can't tell you everything that's buried in my footage. Some are personal memories. Others could become a useful scene in a video, a collaboration, or a stock submission. I don't want to spend hours opening one file after another just to remember what I shot.

**That's why I'm building BlackBox Companion.** I want to see the actual image first, understand what the system already knows about it, and move naturally from *what's in this clip?* to *what can I create with it?* My footage should look and feel like a living library, not a spreadsheet with thumbnails attached.

We already have semantic intelligence stored alongside my recordings. A read-only snapshot on December 6, 2026 showed **65,879 indexed Apple Photos references**, **7,244 existing visual concept records**, and **2,809 assets with candidate visual labels**. The system recognized recurring ideas like **outdoors, children, sports, travel, dining, vehicles, and food**. Those labels aren't blindly approved publishing keywords; they're clues that help me discover what I have.

For me, the interesting part isn't just knowing a label exists. It's opening a card and **seeing the real frame, scrubbing an actual sampled moment, following a related concept, and understanding the next useful action**. The heavier provenance should be there when I need it, but it shouldn't drown out the video.

I want this to feel right whether I'm at my MacBook or checking the library on my phone. The interface should have an opinion: *footage first, context second, meaningful actions third*. And nothing about browsing should erase what we've already learned or force my library through analysis again.

![How actual source footage, existing visual evidence, and my creative decisions connect](docs/showcase/media-intelligence-flow.svg)

*The visual map above represents stored index records—not newly generated video content or approved publishing metadata.*

### Exploring the vectors I already have

![Read-only 3D projection of 1,600 actual source-bound media embeddings, separated into 256-dimensional and 384-dimensional spaces](docs/showcase/semantic-space-preview.svg)

This is built from **my real media embedding records**, not a generic AI point cloud. My index contains **7,244 stored 256-dimensional L3 embeddings** and **9 stored 384-dimensional L3 embeddings**. We sampled 1,600 of them, projected each embedding model into its own 3D space, and rendered the diagram above directly from those coordinates. The positions aren't PCA or UMAP, and distances between different embedding spaces aren't meaningful.

I've added a [Blender scene generator](tools/blender/render_semantic_space.py) that uses these same coordinates to build instanced glowing points, scene labels and a cinematic camera journey. The [read-only exporter](tools/blender/export_semantic_points.py) and [projected data](docs/showcase/semantic-space-points.json) are included for reproducibility. The illustration above is an SVG preview, **not yet a rendered Blender movie**. The export doesn't include my original video files, private asset identifiers, raw embedding vectors or full descriptions.

What matters to me is seeing the structure of the knowledge my media library already contains, then using that understanding to navigate footage naturally.

### Footage is the interface

I'm moving toward reusable, full-card media surfaces instead of a fixed thumbnail-and-text layout. **Assets, semantic search, related recordings, narratives, time-bounded intervals and captured Portfolio media** should use the same immersive source viewer while keeping the relevant contextual overlays for each workflow.

On desktop, hovering previews actual sampled source frames when available. On mobile, holding does the same; tapping opens the expanded source-frame inspector. These are explicitly **sampled frames, not continuous video**. Full-motion playback will require verified, authorized browser streaming from the source, and I won't pretend a filmstrip is already a decoded movie.

## Assets & Opportunities — real indexed footage

The image below is a capture from the owner's real indexed media library, recorded December 6, 2026—not generated demo footage.

### Source-backed suggested interval · mobile

![Actual Companion source video interval with loaded video frame and three source storyboard thumbnails](docs/showcase/assets-suggested-owner-mobile.png)

Each card provides source identity, review interval, semantic context, sampled frames, and operator-facing curation actions. The actual media remains subject to source access and revision verification. The other desktop and related-group captures remain under docs/showcase but are not promoted here until every displayed thumbnail is visibly populated.


## Development continuation and Codex commissioning

For the current source checkpoint, local commissioning instructions and safe parallel development scope, start with [docs/CODEX-HANDOFF.md](docs/CODEX-HANDOFF.md). The accumulated build 9/10 acceptance requirements and implementation status are linked there. Historical sections below describe earlier milestones, not current commissioning evidence.

## Permanent account commissioning (v0.4.0)

**Status: live BlackBox authentication and all 59 submitted records verified; ChatGPT end-to-end commissioning remains pending.** The account screenshots are a dated reference only (December 2, 2026: 59 submitted, zero workspace, $2,808.56 lifetime, $105.62 past 90 days). They do not populate production inventory or prove a live account connection.

The hosted dashboard starts with a dedicated **Companion sign-in** screen. It never asks for a service token. After Companion sign-in, a separate **Connect BlackBox** screen opens the real BlackBox portal in the private browser. Successful BlackBox login is detected automatically and queues portfolio synchronization. After a successful sync, **My Portfolio** becomes the landing page. Account recovery and advanced controls are under **Account**.

For the first visit from a phone, an authenticated owner can issue a thirty-minute, single-use **private setup invitation** through Account settings or authenticated `POST /auth/operator/invitations`. Its token travels in the URL fragment, is immediately removed from browser history, and is exchanged only in an HTTPS POST. The recipient chooses their own Companion password; no MacBook files or `.env` access is required. The server stores only a salted scrypt password hash and invitation hashes in `operator.sqlite3` alongside the inventory database. Redeeming a setup invitation replaces the Companion password and revokes outstanding invitations and previous operator sessions. Existing service credentials and `.env` are unchanged. Expired/reused invitations are rejected. Future device invitations are available from Account settings.

The UI handles locked, disconnected, awaiting authentication, authenticated/importing, synchronizing, connected, expired, and failed-update states. Failed imports preserve the last successful portfolio. A connection failure is distinguished from a Companion sign-in error. The existing metadata preparation and FTPS features remain available after sign-in.

The previous “Invalid bridge token” message was reproducible on **unauthenticated** inventory requests; the same requests succeeded after a valid operator login. Frontend polling made this worse by overwriting the password error. Hosted frontend requests now always use the current origin and secure session cookie, clear obsolete saved connection/token settings, and never send a bearer token. Locked screens poll only the operator-session check. Backend requests without a session or service credential return “Sign in to Companion first”; actual service-credential failures are reported separately.

### Container deployment on cda-macbook.local

`bridge/compose.yaml` runs the bridge, a private Chromium/Xvfb/openbox/noVNC stack, and Caddy. Only Caddy's TLS port 8443 is available on the LAN; the bridge's development port is bound to host loopback. Raw VNC is bound to container loopback. noVNC HTTP/WebSocket requests pass a Caddy forward-auth check against a signed HttpOnly, Secure, SameSite=Strict operator cookie. MCP does not accept the operator cookie and still requires its own bearer token.

The service runs as a non-root user. Browser, SQLite, upload spool, and Caddy certificate data use separate named volumes. The Chromium profile survives container restarts. The browser profile and database are not embedded in a Docker image or committed to Git. No BlackBox password is required in `.env` for portal authentication.

For a new deployment, copy `bridge/.env.example` to `bridge/.env`, configure a random `BRIDGE_TOKEN` and independent random `OPERATOR_PASSWORD` (each at least 24 characters), and set the hostname/origin consistently. Keep `.env` private (mode 600). Start with `docker compose up -d --build` from `bridge/`. The initial development origin is `https://cda-macbook.local:8443/#account`. Runtime secrets for this commissioning host, when generated, are stored only in ignored local files; `.blackbox/operator-access.txt` contains the operator login information.

Caddy uses its internal CA for the `.local` hostname. Export **only** its public root certificate for installation on your own devices:

```sh
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ../.blackbox/companion-root.crt
```

The dashboard also offers **Account → Trust this server on iPhone** with a download of the public root certificate at `/trust/companion-root.crt` (never the private key). Transfer that certificate to the iPhone, install the downloaded profile in Settings, then enable trust for this specific Companion CA under **Settings → General → About → Certificate Trust Settings**. Confirm the certificate fingerprint against the copy exported on the Mac. Do not bypass a browser TLS warning. Use the dashboard over your trusted LAN or VPN; `.local` is not an internet address. For internet reachability, configure a domain/VPN and publicly trusted TLS deliberately; no public tunnel or DNS record is created by Compose.

Caddy serves an immutable dashboard image. After HTML or Caddyfile changes, run `docker compose build caddy` and `docker compose up -d --no-deps --no-build caddy` from `bridge/`; verify the served HTML matches the source and the existing TLS trust remains valid. The narrow Dockerfile-specific build context includes only public dashboard HTML and Caddy configuration. For migration, stop Companion, back up the persistent volumes plus `.env` (the model cache is optional and can be downloaded again), move them to the next host, and adjust the hostname/origin/allowed-host settings. Preserve the browser volume as sensitive account access. Do not run two Chromium instances against one profile. Do not use `docker compose down -v` when upgrading.

### Inventory correctness and recovery

A single dedicated browser handles authentication and read-only inventory capture. The service verifies visible account markers, reads available dashboard totals, navigates collection tabs, captures table metadata and rendered thumbnails, and follows visibly labeled Next controls. Stable remote asset IDs and a verified collection total are mandatory. Filenames and row numbers are never substituted for IDs. Per-asset earnings fields/links are retained when present; aggregate earnings are never distributed across assets or presented as sales-level associations.

All pages of both submitted and workspace collections are captured **before** one SQLite transaction reconciles either collection or earnings. Duplicate IDs, repeated pages, missing metadata/IDs, incomplete totals, stale captures, expired authentication and browser/network errors preserve the last successful snapshot. Removed assets remain accessible by ID with `present=false`. Empty workspace capture requires both a verified zero total and a visible empty-state message. Saved inventory is rendered immediately after Companion authentication. Startup, reload, search and navigation do not open the remote portal. Only the first explicitly connected account without a saved snapshot or an explicit Update portfolio request enumerates both collections.

Synchronization is manual by default. Only enable `PORTAL_AUTO_SYNC_ENABLED=true` when automated account access is permitted by BlackBox; the optional background schedule refreshes account totals only, not every video. `PORTAL_SYNC_INTERVAL_SECONDS` defaults to 86400 seconds with a 24-hour minimum. Deadlines, suspension reasons and observed request counts persist in the existing inventory database. Provider rate limits, access restrictions or failures suspend scheduled requests; reconnect or explicitly retry only when permitted. Full portfolio reconciliation reuses matching, sufficiently fresh detail-cache records; no unverified remote delta feed is assumed. The Account panel shows mode, freshness, progress and request counts. PhotoKit discovery, intelligence and retrieval remain independent of BlackBox.

The adapter uses observed portal labels and table headers, with optional persisted collection URL/table/Next overrides. **Portal adapter settings** in the dashboard can load/save those overrides without terminal access. Only HTTPS URLs on the official portal are allowed; configuration does not accept scripts or credentials. Actual portal structure and stable IDs still need verification after the first live login. The service reports an error rather than fabricating a successful capture if its assumptions do not match the portal.

Production uses `PORTAL_BROWSER_ENABLED=true` and rejects manual snapshot imports through HTTP and MCP, preventing sample snapshots from entering the live database. Regression tests use temporary databases and isolated synthetic browser pages, never the production profile/volumes. The optional operator CLI `bridge/capture_inventory.py` remains available for offline import mode, but is not required for ordinary deployed authentication or sync.

### MCP and ChatGPT registration

The official Python MCP SDK serves Streamable HTTP at `/mcp/`, with initialization, discovery, typed inputs and tool annotations. All HTTP inventory routes require bearer or authenticated operator access; MCP requires a bearer token. Never put tokens or cookies in a plugin manifest, URL, chat, workspace export, or public repository.

| Tool | Behavior |
| --- | --- |
| `list_submitted_videos` | Read captured submissions with dates, total and pagination |
| `get_video` | Read a stable remote asset ID, including presence and available metadata |
| `search_videos` | Search filenames, titles, descriptions and keywords |
| `list_workspace` | Read captured portal workspace separately from local upload files |
| `get_earnings` | Return dated captured earnings or explicitly unavailable |
| `sync_inventory` | Queue live browser synchronization; supplied snapshots allowed only in offline mode |
| `export_inventory` | Export all records as JSON/CSV, independent of display pagination |
| `match_source_media` | Return filename candidates from caller-supplied archive names, not proof of a content match |

On December 2, 2026, the commissioning account's actual ChatGPT web UI exposed **Plugins → Add → Add custom MCP server**, with **Server URL / Tunnel** and **OAuth / No authentication / OAuth or no authentication** choices. The available registration form was rechecked after live inventory recovery. The Platform tunnel setup page currently requires the owner to sign in; no tunnel identity or runtime key has been provisioned by Companion. This is an observed account control, not a blanket statement about Plus eligibility or mobile support. No connection has yet been authorized or created. The current bridge bearer mode alone cannot satisfy that form's OAuth flow; OAuth/secure connectivity must be commissioned before registration. The MacBook `.local` URL cannot be reached by OpenAI's servers directly.

The official [connection guide](https://developers.openai.com/plugins/deploy/connect-chatgpt) documents HTTPS or a [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels). The latter requires Platform tunnel permissions and a restricted runtime key; it is separate from a Plus subscription. A [Sites-hosted plugin](https://help.openai.com/en/articles/20001547-hosting-a-plugin-with-chatgpt-sites) is another documented route, requiring a verified secure connection to the private backend. Neither is treated as provisioned by this code. Local desktop plugin installation does not establish regular iPhone availability.

Completion requires: live login, verification of all actual portfolio records and available fields, successful restart/session recovery, authorized ChatGPT registration, and an actual `@BlackBox` inventory query from the intended iPhone surface. Passing protocol tests is not completion.

### Regression tests

```sh
python -m venv .venv
.venv/bin/pip install -r bridge/requirements.txt pytest httpx
.venv/bin/python -m playwright install chromium
.venv/bin/python -m pytest -q tests
```

Browser tests also need ffmpeg. Tests cover existing mocked FTPS/vision behavior, persistence, complete exports beyond 1,000 records, pagination, stable IDs, duplicate/incomplete/stale capture rejection, transactional recovery, CSV escaping, MCP initialize/list/call, operator cookie/CSRF boundaries, production sample-import rejection, mobile rendering and six-page synthetic capture. They do not submit footage, enter real credentials, or call an AI provider.

## Existing FTPS account access (v0.2.0)

In **My BlackBox**, **Sign in to BlackBox** opens the official `https://portal.blackbox.global/login` page. Website login, earnings, and clip approval statuses remain under BlackBox's control and cannot be read through a private website session by this independent HTML client.

The separate **Verify & connect BlackBox FTP** form sends your email and password over HTTPS to **your own** authenticated bridge, which performs a real read-only explicit-FTPS login and checks access to the configured upload directory. The temporary credentials are held only in the bridge server's process memory (until disconnected or restarted), and are never written into the HTML file or JSON workspace export. The bridge token is required for every account endpoint. **Verify configured account** re-checks stored FTP credentials; **Disconnect temporary FTP login** restores any environment-provided FTP defaults, if configured.

Only use this interface with a bridge you own. Because it is a single-user bridge, anyone possessing its token can use FTP credentials while they are configured. Do not expose this token, password, or an unprotected bridge publicly. The app requires a live bridge; an HTML file alone cannot establish an FTP login. FTPS must support explicit TLS; insecure plaintext FTP fallback is intentionally not supported.

**Testing:** Account login tests use a mocked FTPS service. No real BlackBox credentials have been tested or submitted; BlackBox may reject explicit TLS or require different server settings.

## Deliverable inventory

| File | Purpose |
| --- | --- |
| `blackbox-portable-dashboard.html` | **The portable, dependency-free application**. It can open as an HTML file in many desktop browsers or be hosted as a static file for phones. |
| `bridge/server.py` | Authenticated FastAPI bridge: chunked browser transfers, explicit encrypted FTPS to BlackBox, visual AI metadata. |
| `bridge/compose.yaml` + `bridge/Dockerfile` | Docker deployment on a Mac, x86 server, or Raspberry Pi 5. |
| `bridge/.env.example` | Environment configuration; does **not** contain real credentials. |
| `tests/*` | Mock FTPS, metadata, CSV, browser interaction tests. |
| `dashboard-preview-*.png` | Prototype screenshots of the rendered browser dashboard. |
| `portfolio-preview-account-desktop.png` | Desktop portfolio screenshot with real account totals and the first 20 submitted videos. |
| `portfolio-preview-account-example.png` | Dated mobile portfolio screenshot with real account totals and submitted videos. |

## What works immediately without a server

Open `blackbox-portable-dashboard.html` in a browser. Select multiple videos; enter a batch name; inspect the queue; edit each clip's metadata; import the **current, official** BlackBox CSV template; export a metadata CSV and save/restore JSON workspace snapshots. The HTML has no remote scripts, external fonts, trackers, or build tool dependencies.

**Important:** The HTML carries the *app*, not arbitrary original video files or signed-in BlackBox sessions. Export a `blackbox-workspace.json` for cross-device metadata and re-select the videos if reopening on a different device. Browser local storage, if available, holds an auto-saved snapshot on the same browser profile, but cannot transfer videos between devices. Video preview/AI frame extraction needs a codec the active browser can decode. Unsupported .MOV/.MXF encodings need a compatible proxy or prior conversion.

On iPhone/iPad, opening local HTML from the Files app can be restricted by the Files previewer or WebKit. For reliable cross-phone access, host this *unchanged single HTML file* at a personal HTTPS URL and bookmark it. It remains independently portable; hosting is a convenience, not a frontend build requirement.

## What needs the bridge

Browsers cannot directly create arbitrary FTP/FTPS TCP connections. To get FTP upload and AI metadata without installing clients on every device, host `bridge/server.py` once on your own computer/server and access it over HTTPS from the HTML.

- `Generate metadata`: browser samples **three real frames** (14%, 50%, 84%) and sends low-resolution JPEGs (not the entire original video) to your vision endpoint through the bridge. It returns an English title, concise description, up to 49 keywords, suggested category, and a rights/editorial review flag. Output is a **draft**. Verify accuracy and actual releases before submitting.
- `Upload batch`: browser uploads original footage in sequential **16 MiB** HTTP chunks. The bridge spools one clip on local disk, then independently transfers it using explicit FTPS with encrypted data channel. The browser polls transfer progress. Interrupted browser-to-bridge uploads can resume using the same session identifier if kept in the browser workspace. A completed HTTP intake runs its FTPS transfer on the bridge even if the browser tab closes.
- `Export CSV`: generated metadata is mapped into the **exact header names/order** from your actual imported BlackBox template. Where BlackBox changes its CSV schema, re-import its template and remap columns. No portal-side field values are invented, and unused columns remain blank.

**Current integration boundary:** FTP uploads are genuine when the bridge is configured; they have **not** been tested against a live BlackBox account here. CSV application and final clip submission **still occur in BlackBox's official authenticated portal** because this build has no verified public metadata-submission API. Optional inventory capture uses a separate operator-authenticated local browser profile. FTP completion does not guarantee BlackBox ingested or accepted the clip.

## Setup once: containerized bridge

1. Copy the `bridge/` folder to a machine with a reachable HTTPS endpoint and adequate staging disk space (your Raspberry Pi 5 with NVMe or an x86 host is suitable).
2. From `bridge/` run `cp .env.example .env`.
3. Generate a long bridge token: `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Put the token in `.env`, along with your **real** BlackBox FTP username/password and configured FTPS directory from your portal instructions. Avoid committing `.env`. Use `chmod 600 .env`.
4. To use an OpenAI-compatible vision service, set `AI_CHAT_COMPLETIONS_URL`, `AI_MODEL`, and `AI_API_KEY` on the **bridge**, not in the HTML. The defaults target an OpenAI vision model; model/API usage may incur charges. A compatible local vision server can be substituted if its API supports image messages and JSON responses.
5. Run `docker compose up -d --build` from `bridge/`.
6. Publish **HTTPS** using your own Caddy reverse proxy, Tailscale, or trusted ingress. Bind the bridge container to localhost as configured; do not publicly expose its raw port without TLS. Configure `CORS_ORIGINS` for the hosted dashboard origin or `null` for a local `file://` HTML file.
7. In the HTML, visit **Connections & CSV**, enter the bridge HTTPS URL and access token, then select **Test connection**. Tokens are never serialized into the HTML or workspace export.

The bridge is bound to **127.0.0.1:8795** in Compose. Example Caddy configuration, replacing the domain and static root:

```caddyfile
blackbox.example.com {
    encode zstd gzip
    @bridge path /api/* /mcp /mcp/* /auth/status
    handle @bridge {
        reverse_proxy 127.0.0.1:8795
    }
    handle {
        root * /srv/blackbox-dashboard
        file_server
    }
}
```

Place `blackbox-portable-dashboard.html` in `/srv/blackbox-dashboard/` and open `https://blackbox.example.com/blackbox-portable-dashboard.html`. Set the dashboard's endpoint to `https://blackbox.example.com`. This keeps FTP credentials on the bridge, not in the browser.

### Cloudflare upload limits

Cloudflare proxied requests have an upload-body limit of **100 MB on Free/Pro plans** as of November 2026 (see [Cloudflare 413 documentation](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/4xx-client-error/error-413/)). This implementation uses **16 MiB chunks**, so large videos can pass through such a proxy without a single oversize HTTP request. You still need adequate server storage and appropriate ingress timeouts. FTPS is established *outbound by your bridge*, not through the Cloudflare HTTP proxy.

### BlackBox FTP directory

Legacy BlackBox documentation distinguishes standard footage at `stock_footage` from separate collaborative project destinations. This package defaults to `stock_footage` in `.env` **but does not confirm your account's folder structure**. Verify in your BlackBox portal before real uploads; do not create or guess remote folders.

### Compatibility and accuracy limits

- Browser app requires modern HTML5 and JavaScript. The local HTML may be constrained by mobile file viewers and browser security policies.
- For accurate AI metadata, the active browser must be able to decode sample frames. The bridge **does not re-encode**, remove audio, or guarantee BlackBox's accepted frame rates, aspect ratios or release requirements.
- The template is a user-supplied file; validate all mappings. The generated metadata is a draft until accepted by BlackBox.
- A restarted bridge loses in-memory **FTPS job statuses**. Partially sent *HTTP chunks* can be recovered by their server-side session ID if the client preserved it. Finished job status isn't permanently archived.
- Stale incomplete uploads occupy local spool storage until manually cleaned; provision sufficient space and periodically inspect its spool volume.
- Browser tokens live only in sessionStorage when the browser supports it; use a secret manager/OS password manager for durable storage. Do not distribute a file with tokens added by hand.
- The website login and FTPS login are independent. Portal earnings, status, and metadata submission are not synchronized.
- This prototype does not automatically create collaborative BlackBox projects, attach release documents, retrieve sales/account data, or programmatically import the metadata CSV into BlackBox.

## Tests

```bash
pip install -r bridge/requirements.txt pytest httpx playwright
python -m pytest -q tests/test_bridge.py
# Browser test needs Playwright + a locally installed Chromium and ffmpeg:
python -m pytest -q tests/test_frontend.py
```

The automated tests mock BlackBox FTPS and the vision provider. **No real uploads or external provider requests were executed.**

## Design priorities for later revisions

Keep the core HTML independently portable and BlackBox-neutral. Evolve the bridge via versioned APIs rather than hard-coding BlackBox UI HTML. Use connector adapters for official partner APIs if BlackBox eventually documents one. Consider background transfers to remove iOS tab-lifecycle limitations and local video preflight transcoding (FFmpeg) as separate bridge features rather than browser-heavy dependencies.

### Deployed onboarding regression

`tests/deployed_onboarding.py` is an opt-in check against the actual Caddy HTTPS origin. It uses an ephemeral Linux Chromium profile with the exported Companion CA explicitly trusted (certificate checking stays enabled), never the production browser profile. It verifies signed-out isolation, a persistent incorrect-password message, valid operator sign-in, cookie-authorized inventory requests, legacy token migration, reload, account settings, logout, protected BlackBox login, and mobile widths of 320, 375, 390 and 430 pixels. It does not redeem a production setup invitation, change the real password, enter BlackBox credentials, or seed production inventory. Run it in an ephemeral container on the Compose network with `LIVE_CA` pointing at the public CA certificate. The unit enrollment tests use temporary credential databases.

## Local automatic metadata and the BlackBox plugin

The deployed bridge uses **local Ollama vision inference**, with `qwen3-vl:2b-instruct` on the MacBook. No paid API key, keyword credits, or cloud fallback is used in this mode. Browser video import automatically samples chronological frames and generates a title, description, keywords, category and rights-review flags. You can edit or regenerate the result. Inferred metadata is a draft, not a guarantee of factual accuracy, releases, or approval. If the local model is unavailable, generation fails explicitly instead of charging an external provider.

Metadata drafts are stored persistently alongside inventory with generation time, model, sampled-frame hashes and an optional previous-metadata baseline. Existing submitted metadata can be used to draft an improvement; this does not modify an approved/submitted portal asset. Whether BlackBox permits a particular remote edit still requires authenticated portal verification.

Three additional MCP tools are available: `generate_video_metadata` (automatic local inference, optionally against an existing asset), `list_metadata_drafts`, and `export_video_metadata` (CSV or XML). The dashboard also exports XML sidecars. **XML is Companion's own sidecar schema, not a claimed BlackBox XML import format.** For BlackBox CSV import, use the official template mapping already supported by the dashboard. Model generation and revision drafting do not upload or submit footage.

The default Compose deployment includes the Ollama inference container and a persistent model volume. A one-shot initializer pulls the configured local model automatically before the application starts. Thus the application, browser, database and inference service can migrate together. CPU execution is slower than native Mac GPU inference. For optional native acceleration, set `OLLAMA_URL=http://host.docker.internal:11434` and run the same local model in native Ollama. Never select a `-cloud` model when local-only operation is required. Model/API usage is separate from the ChatGPT subscription.

References: [Ollama vision API](https://docs.ollama.com/capabilities/vision), [structured outputs](https://docs.ollama.com/capabilities/structured-outputs), and the [local vision model](https://ollama.com/library/qwen3-vl:2b-instruct).

The intended product is an invocable **@BlackBox** plugin with account inventory, earnings and metadata tools. The private MCP server now exposes inventory and media-intelligence tools. Tool availability in an installed ChatGPT plugin must be verified separately. Secure ChatGPT connectivity/OAuth, installation and an actual iPhone conversation remain required before that integration is complete. Plugin Management was checked for an existing BlackBox provider; no relevant provider was returned, so this remains a custom integration.


Commissioning validation (December 2, 2026): 34 regression tests passed; the real Caddy HTTPS mobile onboarding check passed; a real local vision inference completed inside the Ollama container using an isolated test database. Production account inventory is not seeded with test assets. Live commissioning subsequently verified all 59 distinct submitted asset IDs across six portal pages, persisted thumbnails, the zero-item workspace, and account earnings through both HTTPS and MCP. Companion portfolio pagination and four mobile widths passed a real Caddy HTTPS browser check, including a protected noVNC RFB WebSocket handshake. BlackBox authentication survived service recreation without re-entry. Extended per-video metadata is read through the actual disabled View form; requests are paced, HTTP 429 responses trigger backoff, and a separate private detail cache avoids repeated requests. Complete inventory replacement remains transactional; a failed extended import keeps the last complete inventory snapshot. Following a Docker storage journal failure, the preserved SQLite databases passed integrity checks and persistent write/read recovery was verified. ChatGPT plugin installation and an actual regular iPhone conversation remain pending; a successful MCP query alone does not mark that integration complete.


Persistent-browser recovery now uses a stable Compose hostname and an exclusive profile guard before removing stale Chromium Singleton symlinks from a recreated container. Live browser owners are not displaced; cookies and session databases are preserved. The deployed HTTPS browser check additionally waits for the actual BlackBox password field to be present, rather than accepting only a loaded noVNC frame.


## Private ChatGPT tunnel

The optional `chatgpt` Compose profile runs the official OpenAI tunnel client as an outbound-only container. It targets `/mcp-read/` on the internal bridge network. That endpoint requires a separate `MCP_READ_TOKEN` and registers read tools for portfolio data, media references, analyses, semantic search and evidence inspection. The installed plugin version must be refreshed to advertise added tools. Upload, FTPS, session controls, synchronization, administration, and metadata generation are absent from this surface. The existing dashboard retains its local functionality. No new host ports are published.

Each self-hosted deployment must provision its own tunnel associated with its intended personal ChatGPT workspace, its own runtime key with tunnel Read + Use access, and its own random MCP read token. Never reuse this commissioning account's secrets or tunnel identity. Store the control-plane key, tunnel identity, and `MCP_READ_AUTH=Bearer <read-token>` in ignored `.env.local` with mode 600; store the matching `MCP_READ_TOKEN` in private `bridge/.env`. The runtime key remains inside the tunnel container; only the MCP bearer reaches the internal read endpoint.

Start or recover using `docker compose -f bridge/compose.yaml --profile chatgpt up -d --build`. Both services restart automatically with Docker. The tunnel waits up to 90 seconds for the bridge listener. Check readiness using `docker compose -f bridge/compose.yaml exec -T chatgpt-tunnel python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/readyz').status)"`. The health UI remains container-loopback only. Preserve all browser/database volumes when migrating hosts. The stable tunnel identity survives container and host changes; this does not use an ephemeral public URL.

In ChatGPT Plugins, add a custom MCP server named BlackBox, select Tunnel, select the deployment's tunnel ID, and choose No authentication for the additional app-level OAuth selection. This is appropriate only with the private workspace tunnel and backend static authentication configured as above. Review discovered tools before installing. An actual regular iPhone conversation must still be verified separately.

To revoke access immediately, stop `chatgpt-tunnel` with Compose. Remove the BlackBox plugin from ChatGPT, revoke its dedicated runtime key in Platform, and delete the tunnel when no longer needed. Rotate `MCP_READ_TOKEN` independently to invalidate backend access. These actions do not require logging out of BlackBox or deleting inventory/profile volumes. Local generation uses Ollama; unlimited retries here do not invoke OpenAI model APIs. Generation and remote submission are not exposed by this read-only registration.


## Reference-based Assets runtime (initial implementation)

The **Assets** tab catalogs existing video references without importing originals. This initial provider supports read-only filesystem roots visible to the worker. Set `MEDIA_SOURCE_ROOTS` to a JSON object mapping source names to container paths, and mount each corresponding host folder **read-only** using a Compose override. Example: `MEDIA_SOURCE_ROOTS={"archive":"/media/archive"}` with `/Volumes/Archive:/media/archive:ro`. Neither source repository needs deployment. No folder is implicitly granted access. Link footage using its source and relative path in Assets.

Catalog metadata is persisted in SQLite; disconnected originals remain discoverable. Preview uses authenticated HTTP byte ranges, 64 KiB reads, two concurrent streams, `preload=none`, and no-store responses. The browser's native player still buffers media for playback; this is not a zero-byte frontend guarantee. Original files, proxies and extracted frames are not persisted by this runtime.

Analyze samples four chronological temporal windows with two frames per window, pipes bounded JPEG output directly from FFmpeg into the existing local Ollama model, and persists timestamped descriptions/keywords. Windows are **not** detected scene boundaries or verified action segments. Jobs reuse a deterministic asset/revision/model-digest/prompt/sampling identity. SQLite atomic claims coalesce concurrent submissions; stale or failed jobs can retry. Original revision observations are filesystem identity/size/mtime/ctime, not a claimed content checksum. Virtual batches store asset IDs only.

Current diagnostics report encoded frame bytes, inference-job duration, time to first frame, playback source bytes, cache hits and prevented duplicates. Decoder source bytes and peak memory are explicitly unavailable pending instrumentation. Four focused automated tests cover source boundaries/revisions, exact/suffix/invalid ranges, ten simultaneous requests coalescing into one job, and bounded JPEG extraction from generated 4K media. The full 38-test regression suite passes. This is not yet large-4K memory evidence.

**Remaining commissioning:** remote HTTP/object-storage providers, direct source authorization, source-side worker dispatch, hierarchical scene detection, actual vector semantic search, metadata synthesis from saved observations, edit decisions, streaming publication, restart recovery of queued jobs, and representative real-media/4K measurements. Assets currently searches filenames and saved observations using text matching; it does not claim semantic vector search. The private ChatGPT tunnel remains the existing read-only portfolio surface; new Assets operations have not been exposed through it.


Network sources use the same registry: an SMB or NFS share mounted on the worker host can be exposed to the container read-only. `/api/assets/sources` reports availability and retains disconnected sources. Native remote HTTP/WebDAV/S3 resolution remains pending; these protocols are not accepted as filesystem paths. iCloud Drive and Photos require a native availability-aware adapter before claiming strict no-download access. Apple-managed placeholders and Photos Library internals are rejected by the initial filesystem adapter; do not configure an iCloud-managed root as a generic filesystem root. A browser file picker does not provide a persistent iPhone Photos source.


## Apple representation proof of concept

The media policy prohibits **Companion-owned persistent video/image copies**, while permitting transient decoding and provider-managed preview representations. It does not promise that Apple will avoid its own caching. Existing generic filesystem protections remain: cloud placeholders and Photos Library internals require an Apple-aware adapter.

`agents/apple` is a Swift package with an `AppleMediaCore` library declaring macOS/iOS support and a macOS diagnostic executable. Build/install the diagnostic with `agents/apple/build.sh`; it installs the ad-hoc-signed app under `~/Library/Application Support/BlackBoxCompanion/CompanionPhotosProbe.app`. macOS requires the owner's Photos permission. This is a diagnostic, not a production source agent or an installed iOS application.

The diagnostic discovers the 100 most recent videos, resolves a cloud identifier when available, requests `.current`/`.fastFormat` playback, extracts three timestamped frames through AVAssetImageGenerator, and tries AVPlayerItemVideoOutput if generation fails. Core Graphics/ImageIO performs bounded JPEG encoding on a worker. Requests have deadlines; playback is released after inspection. The UI displays a report with frame times, dimensions, hashes, error domains/codes, playback access-log telemetry, process high-water RSS and block-output deltas. Those metrics exclude Apple service memory/I/O; access logs do not account for every PhotoKit or image-generator transfer. A network-disabled PHAssetResourceManager prefix read is reported independently of player-item availability. Neither is represented as proof that the complete original resides on disk.

The registry now retains per-representation revision, capability, availability and evidence records. The experimental `bridge/apple_representations.py` resolver is disabled unless `EXPERIMENTAL_ICLOUD_WEB=true`; it accepts an injected authenticated PyiCloud session, resolves only an explicitly requested reduced representation, verifies a single-byte Range response, rejects redirects/ignored ranges, and closes the response. It performs no login and persists no URL/video. This is not yet wired into the dashboard or FFmpeg; URL expiration, actual playback compatibility and Apple authentication are unverified. No PyiCloud dependency or account credentials were added to the deployment.

Validation: native Swift package compiled on the MacBook; all 40 Python regression tests passed, including six focused media-runtime tests covering representation-specific operation selection and simulated iCloud Range refusal. **Actual cloud-only Photos sampling remains pending Photos authorization and a representative cloud-only asset.** Shared-core iOS compilation, persistent change-token reconciliation, live cloud streaming, exact transfer/cache measurements, frame delivery into Ollama, deterministic native-analysis persistence, agent dispatch from Companion and embedded web/MCP playback remain unfinished. A native AVPlayerItem is never assumed to be an external streaming URL.

References: [fastFormat](https://developer.apple.com/documentation/photos/phvideorequestoptionsdeliverymode/fastformat), [deliveryMode applies to current version](https://developer.apple.com/documentation/photos/phvideorequestoptions/deliverymode), [network-disabled resource reads](https://developer.apple.com/documentation/photos/phassetresourcerequestoptions/isnetworkaccessallowed), [playback access logs](https://developer.apple.com/documentation/avfoundation/avplayeritemaccesslogevent), [PyiCloud representation mapping](https://github.com/picklepete/pyicloud/blob/master/pyicloud/services/photos.py).


## Media intelligence and curation architecture

The capability audit, domain contracts, dependency boundaries, destination policy specification and milestone acceptance gates are maintained in [docs/MEDIA-INTELLIGENCE.md](docs/MEDIA-INTELLIGENCE.md). The implementation remains incremental: native cloud-only commissioning, semantic retrieval, curation studio, rights workflows and authorized publication are not complete.

`bridge/media_intelligence.py` provides representation-aware analysis identities and typed immutable observations. The local temporal worker stores inferred interval descriptions with frame hashes, representation/content revisions, sampled coverage and producer identity in the same SQLite transaction as successful job completion. An API/MCP reader can inspect persisted intervals without fetching originals. Fixed sample windows are still not detected scenes or actions.

`bridge/blackbox_destination.py` exposes a partial, versioned policy from the public FAQ and observed current Success Guide sections and explicit unresolved contributor requirements. Original-quality facts are required for provisional technical results; preview measurements do not pass original requirements, and incomplete policies never report submission ready. The historical workbook capture in `bridge/policies/blackbox-template-2024-05-10.json` retains headers, category labels and known discrepancies from the user repository. It does not claim current portal import compatibility or numeric category IDs. Official FAQ and terms capture hashes/observation times are recorded; terms retrieval does not imply acceptance or legal interpretation.

New private API reads: `/api/destination/policy`, `/api/destination/categories?version=current`, `/api/assets/{id}/observations`, and `/api/destination/resources/discover` (authenticated portal link discovery only). New full/private MCP reads: `get_destination_policy`, `get_categories`, `inspect_segment`. The separate installed ChatGPT read tunnel still exposes its existing six portfolio tools. Forty-five Python regression tests pass for this increment; live Apple behavior still requires commissioning.


## Verified native media intelligence

The native Photos agent has registered 100 recent video references and completed actual source-side sampling and local inference on short, long, landscape 4K and portrait 4K recordings. Native Qwen3.5 9B/MLX completed the baseline inference in 33.7 seconds; Docker Qwen3-VL 2B/CPU took 279.1 seconds. Model and execution environment both differ, so this is a pipeline comparison. Interactive native playback stays independent from sampling. No original or sampled JPEG files are exported during analysis; Apple-managed caching and total provider transfers remain unmeasured.

**Assets** provides reference browsing, persisted descriptions, timestamped hybrid search results and actual indexing coverage. Discovery currently covers the 100 most recent videos, not the entire Photos library or still images. L0/L3 sampled evidence is implemented; shot/action segmentation, visual embeddings and full-library discovery remain pending. See [the capability and commissioning record](docs/MEDIA-INTELLIGENCE.md).

The optional **semantic** Compose profile separates query embeddings from vision and indexing. It runs a resident, two-thread local encoder plus authenticated private Qdrant HNSW retrieval. SQLite retains observations and recoverable float32 vectors; FTS5 provides lexical search. No new host ports are published, and existing Ollama weights are shared read-only with the query service. To provision this profile, run `python3 bridge/setup_semantic.py --photos-profile host` on this MacBook, or use `--photos-profile container` when native Mac inference is unavailable, then run the startup command printed by the script. Existing account credentials and volumes are preserved. The script creates ignored mode-0600 service configuration; do not commit it.

Search embeds only the query and uses indexed knowledge. It does not resolve originals or invoke vision. Query caches are model-digest scoped, and lexical degradation is reported explicitly. Qdrant is rebuildable from SQLite through a durable reconciliation queue. The 300 ms p95 goal is a benchmark target, not a claim for every library size or hardware configuration.

### ChatGPT footage browser

The private read tunnel exposes `search_footage` with an MCP Apps browser. Search
uses the existing text vector and lexical index, returns one result per video,
and respects the existing personal/commercial sharing scope. Ranking is not a
confidence score. The player opens up to 20 seconds at a time, with a next
window for longer sources. Posters and previews travel through the authenticated
MCP connection; no public media URL or permanent credential is sent to the UI.
Media is carried in app result metadata, never in model-facing text or
structured content. Hosts that strip result metadata cannot play previews.

PhotoKit previews require the paired Mac agent to be online and the source to be
available locally. The browser never authorizes iCloud retrieval. Registered
filesystem videos require ffmpeg and ffprobe in the bridge. If a source is offline,
changed, private, or requires network acquisition, the preview is unavailable.
Playback is bounded to 8 MiB per preview, two sessions and 16 MiB of retained
preview data per bridge process. Chunks contain at most 192 KiB of media
(256 KiB base64), carried only in MCP result metadata for the app. Posters are
limited to 256 KiB. Sessions expire after three minutes. The native Photos
worker retains its existing 24 MiB export ceiling; the bridge rejects chunks
above the smaller MCP limit. Encoding and serialization have transient memory
costs in addition to the retained preview budget.

After a reviewed bridge deployment, refresh the installed BlackBox plugin's
tool discovery. Try “@BlackBox find workshop footage.” Hosts must support MCP Apps
and allow video data URLs in the widget sandbox. Verify actual playback and
seeking in the target ChatGPT client, including iOS; host support varies.

The existing authenticated HTTP alternatives remain available to Companion:
`/api/media/browser-previews/{session}/video` supports byte ranges for native
previews, and `/api/assets/{asset}/stream?revision=...` serves registered
filesystem sources. These routes require operator authentication and are not
public ChatGPT URLs. A separately authorized HTTPS media gateway could be
commissioned for direct ChatGPT delivery; no gateway is enabled here.

The widget uses a `data:video/mp4` source because the MCP Apps default CSP
permits data media. The host may impose a stricter policy or omit result
metadata. Standalone sandbox playback does not establish ChatGPT or iOS
support. Verify tool discovery and playback in the target ChatGPT client
after the normal reviewed deployment.

Qualification on 2026-12-29: the RPC test checks the actual response envelope,
including a 263,000-byte upper bound for a full preview chunk. A local synthetic
serialization probe measured 262,331 bytes for a 196,608-byte chunk. With two
8 MiB buffers allocated, Python traced peak memory was 17,631,125 bytes. This
probe excludes native worker, FFmpeg, browser and transport overhead; it is not
a process RSS or production load measurement.

The browser tests use a simulated MCP Apps host with a restrictive CSP at
desktop and phone widths. They verify H.264 decoding, seeking and release
after playback. They do not establish ChatGPT host or iOS support. Search and
poster requests never open a video preview; selecting Play opens one.
Search and poster admission each allow two concurrent requests; filesystem
probing and encoding share one slot.
