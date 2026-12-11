# Use Companion without an AI session

Double-click **[Open Companion.command](../Open%20Companion.command)** in the
project folder. It opens the installed Mac app and the website, starts existing
Companion containers if needed, and restores the existing encoder registration
if it is unloaded. It preserves installed images, settings, permissions and
volumes. It does not rebuild, download models, reset data or request new access.

Website: **https://cda-macbook.local:8443**. Use your existing Companion sign-in.
The Mac must be reachable on your trusted network. Use the existing trusted
Companion certificate; do not bypass a certificate warning.

**Current Chrome setup blocker:** Chrome does not yet trust the existing
Companion CA. Its public certificate is prepared locally at
`.blackbox/companion-root.crt`. Trust-store installation requires your explicit
approval; it has not been performed automatically. The native app works while
that browser setup step remains outstanding.

Mac app: `~/Library/Application Support/BlackBoxCompanion/CompanionPhotosProbe.app`.
Keep it running and the Mac awake for automatic Photos acquisition. Closing
the browser does not stop the engine. Laptop sleep suspends useful work; this
is not an independently hosted cloud service.

## One engine, two interfaces

* The bridge is the shared engine: discovery records, policy, scheduling,
  intelligence, SQLite evidence and Qdrant synchronization.
* The Mac app supplies authorized PhotoKit access and a native library/Studio
  interface. It follows the bridge's jobs rather than owning another scheduler.
* The web app uses the same engine and persisted library.
* The local encoder serializes visual and caption model residency in one
  supervised process. An inference deadline restarts that existing service;
  durable jobs and evidence remain in the bridge.

Browse media in the website's Assets view or the Mac library. In the Mac app,
select an indexed recording and open **Intelligence Studio**. Activity shows
current coverage; selected evidence exposes the actual stored descriptions and
embeddings. A source-deferred recording can legitimately have no sampled evidence.

## What runs automatically

Existing enabled policies continue discovery, source acquisition, cached-frame
captions, sampled summaries and vector synchronization. Cloud samples now feed
the existing private derivative cache so the caption/summary stages can proceed
without another source download.

The existing cloud consent still permits at most 12 attempts/hour, one source
at a time, and videos up to 120 seconds. Images remain outside automatic
analysis under your current policy. No permission was broadened.

## Check or recover

The launcher can be checked without starting anything:

```sh
./Open\ Companion.command --check
```

Open **Intelligence Studio → Activity** for current evidence coverage and
**Models** for runtime state. Coverage facets overlap. Sampled summaries are
model-inferred descriptions of sampled frames, not full-video verification.
The all-vector hourly publication field remains unavailable where the existing
API has no authoritative gross-publication receipt; coverage history reports
measured changes instead.

If the engine is unavailable, open Docker and run the launcher again. If
Photos acquisition is unavailable, open the installed Mac app and check its
existing authorization/status. Do not re-pair, reset the catalog, clear caches,
reindex everything, or run `docker compose down -v` as a recovery shortcut.

If a model is busy, let its bounded request finish. Repeated failures should
appear in error/backoff telemetry rather than masquerading as successful work.
The encoder retains the configured launchd KeepAlive supervision.

For the exact release, tests, measured throughput, retained recovery refs and
remaining constraints, see [ENGINEERING-RECOVERY.md](ENGINEERING-RECOVERY.md).
Full hydration and 7,000 meaningful vectors/hour are **not** established.

## Native update identity

`python3 agents/apple/local_signing.py` prints the read-only local signing plan.
With explicit owner approval, `--install` creates a non-extractable signing key
in the login keychain, trusts its certificate only for code signing, and pins
its fingerprint for existing build/commission helpers. It leaves the installed
app and Photos permissions untouched. The first transition from ad-hoc signing
can require Photos authorization; continuity must be checked across a subsequent
changed build before calling it verified. This identity is for this Mac, not an
Apple-notarized distribution release. Native diagnostics display the Git source
revision and whether the build included modified tracked source.
