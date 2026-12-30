# QOE-01: architecture and research applicability

## Scope and evidence

QoE supplements Proxy 2 qualification. The approved five workspaces and the private
MCP tunnel remain unchanged. The integration candidate is not production. No
standardized MOS, ITU compliance, native ChatGPT acceptance or cloud qualification
is implied by the measurements below.

## Architecture

The existing preview broker and encoder own source access, authorization, admission,
cache identity and cleanup. The QoE observer consumes their measured durations;
it does not acquire media. Web and MCP observe the actual player, while the native
adapter observes the existing AVPlayer. The PhotoKit worker reports its existing
phase timings through the authenticated broker. One local SQLite writer accepts
bounded batches without waiting in playback. Failure or pressure drops telemetry.
No media, paths, credentials, URLs, transcripts or filenames are stored.

Events use schema v1, session/trace/span identifiers, a sequence number and one
monotonic clock domain. The server pseudonymizes identifiers with a local HMAC key
before persistence. Server stage durations are measured in the server or native
worker and are never computed by subtracting clocks from different processes.
Duplicate sequence numbers are ignored; summaries are rebuilt in sequence order.
The state machine permits overlapping pipeline stages and cache shortcuts, and
separately validates player transitions. Unfinished sessions can be reconciled
as expired failures. A player can replay the existing representation without
another source acquisition.

The existing authenticated bridge owns ingestion. The MCP tool is app-only and
rechecks asset access. The native endpoint authenticates the agent and checks its
source registration. Access to the diagnostics endpoint requires the existing
operator authentication. Queue overflow and persistence errors are counted.
Retention defaults: raw events 7 days, session summaries 30 days, benchmark
summaries 180 days. Pruning occurs during writes; idle databases can retain
expired rows until the next write. Telemetry stops below a 512 MiB free-space
reserve. SQLite tables use their own version ledger; no global schema version
or existing media records are modified.

## Research applicability matrix

H = useful directly, M = useful with adaptation, L = limited. These are engineering
assessments, not compliance claims. All approaches require representative sampling.

| Reference | Metrics / method | Requirements and limits | Short clips | HTTP | MCP Blob | PhotoKit / iCloud |
|---|---|---|---|---|---|---|
| [ITU P.1203](https://www.itu.int/rec/T-REC-P.1203) | Parametric audiovisual streaming quality and stalls | Model inputs include coding and temporal delivery information; use the relevant model and its scope. No compliant implementation here. | M: short sessions need separate startup evidence | H: progressive/adaptive delivery | M: transfer is not streaming; model only with defensible inputs | L: acquisition precedes delivery; measure separately |
| [ITU P.1204](https://www.itu.int/rec/T-REC-P.1204) | Video quality models for streaming | Model variants have specific input and resolution assumptions; validate model domain | M | H | M: evaluates representation, not widget transfer | L |
| [ITU P.917](https://www.itu.int/rec/T-REC-P.917) | Controlled subjective tests of initial loading delay | Requires human subjects, test conditions and ratings; not an automatic score | H | H | M: adapt test harness and document deviation | M: include visible wait as a separate condition |
| [Netflix VMAF](https://github.com/Netflix/vmaf) | Full-reference perceptual comparison | Align frames, normalize geometry and color, record model and scaler; not a universal measure of text/HDR | H | H: compare delivered representation | H: compare decoded proxy | L: does not measure retrieval |
| [Mux OVE](https://www.mux.com/docs/guides/data-overall-viewer-experience-metric) | Composite viewer experience | Vendor metric and implementation; use as conceptual reference, no external service required | M | H | M | L |
| [OpenTelemetry](https://opentelemetry.io/docs/) | Traces, spans, metrics and context propagation | Bound attributes and cardinality; local storage is sufficient. IDs correlate clocks, not absolute monotonic values | H | H | H | H |
| [HTMLMediaElement](https://developer.mozilla.org/en-US/docs/Web/API/HTMLMediaElement) | Media lifecycle and seek events | Feature detect; waiting during initial load or a seek is not a rebuffer | H | H | H | L |
| [VideoPlaybackQuality](https://developer.mozilla.org/en-US/docs/Web/API/VideoPlaybackQuality) | Total and dropped frames | Browser support varies; absence means unknown, not zero | H | H | H | L |
| [requestVideoFrameCallback](https://developer.mozilla.org/en-US/docs/Web/API/HTMLVideoElement/requestVideoFrameCallback) | Presented-frame callback | Feature detect; loadeddata is a decoded fallback, not proof of presentation | H | H | H | L |
| [AVPlayerItemAccessLog](https://developer.apple.com/documentation/avfoundation/avplayeritemaccesslog) | Native playback access events | Network access logs are not PhotoKit transfer accounting; local items may have no entries | H | H | L | M: instrument PhotoKit separately |
| [Core Web Vitals](https://web.dev/articles/vitals) | Page loading, responsiveness and stability | Page metrics complement player metrics; not a video startup metric | M | H | M: host controls outer page | L |

## Measurement rules

TTFF is intent to presented frame, or explicitly labeled decoded/readiness fallback.
Report n and coverage with p50/p75/p95/p99; nearest rank is unstable for small n.
Denials remain in owner-intent success, and eligible success excludes only explicit
admission denials. Unknown and expired sessions must be visible. Rebuffer begins
only after playback starts and excludes deliberate pauses and seeks. Browser
replay and seek measure their own intent-to-resume intervals. Compare cold local,
cloud and cache hits separately; never infer source residency from a proxy hit.

Initial objectives: eligible startup >=99%; local cold TTFF p95 <=2s; cached replay
p95 <=100ms; cached reopen p95 <=250ms; search p95 <=500ms; cached seek p95 <=250ms;
rebuffer ratio <1%; fullscreen success >=99%; required release failures zero.
Cloud objectives require representative observed samples. No combined score is
used to authorize release. Independent dimensions are unvalidated engineering
scores, not MOS.

## Cache and source audit

Proxy identity includes asset, source revision, range and encoding profile/version.
Authorization is checked again on access; active cache references are pinned.
Shared flights prevent duplicate work, publication validates encoded media, and
bounded cache eviction respects active leases. Source acquisition and encoding
have separate budgets. The native agent does not download originals for search
or thumbnail browsing. Unknown cloud transfer cost remains conservatively charged.
No speculative cloud retrieval is authorized.

## Qualification and rollback

Compare the same corpus, profile, revision, hardware and runtime settings before
and after. Record source acquisition, queue, encode, transfer, decode, presentation,
replay, CPU, memory and disk independently. A synthetic proxy-only benchmark does
not explain the historical 65.22s end-to-end observation. Native and actual
ChatGPT iOS acceptance are separate gates. Preserve the previous runtime and
signed app; revert a failed candidate using the existing controlled procedure.
This change does not activate production or alter quotas.


## Qualification evidence and remaining gates

The signed staged agent was built without installing it. An isolated local broker
used a real locally available portrait asset, while a second asset returned
network-required and was not downloaded. With other tests running concurrently,
the first local proxy became ready in 6,683 ms: claim 2,177 ms, native resolution
74 ms, native export 1,016 ms, encoding 2,313 ms, validation 182 ms and upload
460 ms. These spans overlap and do not sum to elapsed time. The same proxy
reopened from the server cache in 3.6 ms without another source acquisition.
This is one server-side sample, not a first-frame measurement or a latency
distribution. It does not explain the historical 65.22-second observation.

[Partial benchmark report](qoe-01-benchmark.json) uses a derived expanded proxy
as reference, not the original. The three profiles were 112,457 / 207,104 /
574,805 bytes. VMAF was 58.5 / 59.0 / 97.3 respectively, but profile dimensions
differ, the first two required a -2 frame alignment, and the reference is
already encoded. These results are diagnostic only; they cannot establish
original fidelity or rank the profiles for release. Eleven of twelve corpus
cases remain unbound. HDR is explicitly unscored until tone mapping is qualified.

Run the benchmark with a private local bindings file (never commit paths or
originals): `python tools/qoe_benchmark.py tools/qoe_corpus.json --sources
/private/bindings.json`. A binding maps corpus IDs to
`{"path": "/local/authorized.mp4", "reference": "original"}`. Compare matched
reports with `--baseline /private/baseline.json --fail-on-regression`. Missing
cases, incomparable environments and material metric regressions require review.
The benchmark uses a global alignment search within two frames; inspect
motion, text, color, audio sync and decoder compatibility separately.

Production activation remains gated on complete real corpus and source
qualification, actual web/native/MCP first-frame measurements, cloud admission
when capacity permits, and actual ChatGPT iOS acceptance. No production
activation, profile change, quota change or external telemetry was performed.

## Handoff quality cycle

The authenticated summary returns objectives with sample counts and a
`quality_worklist`: verified misses first, then insufficient evidence. The
initial reporting threshold is 20 observations; this is a screening threshold,
not statistical proof of a 99% objective. Local cold, cached seek and browser
cached replay objectives use separate cohorts. Handoff should attach the
summary and matched benchmark comparison to the current revision, select one
bounded verified deficit, run the existing project checks plus the benchmark
regression gate, and record the result in the next checkpoint. Missing evidence
remains a qualification task. No score or worklist entry authorizes deployment.

Native AVPlayer view readiness is recorded separately from a decoded pixel buffer
observed through AVPlayerItemVideoOutput. The periodic observer gives a
sampling bound, not a display presentation timestamp. If no buffer is observed,
readiness alone does not count as a successful measured first frame.

A subsequent signed build of 41290a5 repeated the isolated local-path check: 4,051 ms to proxy readiness, 34 ms native resolution, 700 ms native export, 858 ms encoding, 57 ms validation, 181 ms upload and 2.4 ms cached reopen. Other tests were running concurrently. A second source required network access and was not downloaded. This does not measure native UI or browser first frame.

### Regression run scope

The broad Python run passed 694 tests before interruption during the unrelated
256-source render stress case. The remaining collection passed 401, skipped 4,
and initially failed 10 browser checks. Those checks used obsolete navigation,
request fields or an extra playback consent step. After reconciling them with
the current workspace and authorized playback contracts, all 10 passed in
focused reruns. The 256-source case was not completed; this is not a clean
single-run full-suite pass. The Swift suite passed 26 tests and the final
focused QoE/MCP run passed 31. No actual ChatGPT iOS or cloud acquisition
acceptance was performed.
