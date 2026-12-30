# QOE-03: Perceptual quality and encoding efficiency

## Status

Exploratory candidate only. The integration base is 9592b6c; production was not
activated and the Proxy 2 profiles, cache identities and retrieval policies
remain unchanged. The benchmark is not an original-reference qualification or
an iOS acceptance result. See [the measured report](qoe-03-benchmark.json).

## Evidence and limits

A signed, opt-in PhotoKit probe checked 52 metadata-selected owner assets with
network access disabled. PhotoKit reported network required for all 52
originals. Local observation metadata was not proof of original residency.
A separate local-only preview path produced one derived Expanded portrait
reference; five additional candidates were unavailable. No cloud original was
downloaded. Other content categories, original references, HDR and codec
diversity remain unqualified.

The same three-second derived reference was encoded three times per variant.
The report includes output size, encode samples, child CPU, decoder timings,
SSIM, PSNR, VMAF and a three-objective Pareto frontier. Times are local
measurements, not end-to-end playback promises. Child RSS is a cumulative
high-water mark, not per-encode memory. VideoToolbox was available on this
machine; its result does not establish equivalent quality on other hardware.

For this sample, Standard was 205,082 bytes, 231.2 ms median, VMAF 96.460
and SSIM 0.96399. The CRF 26 experiment was 192,505 bytes, 175.4 ms,
VMAF 97.170 and SSIM 0.96247: 6.13% fewer bytes and 24.13% less encoding
time, with a small SSIM decrease. This is a trade-off on one derived sample,
not evidence to replace Standard. VideoToolbox was 21.78% smaller but 43.56%
slower with VMAF 1.740 lower. The 18 fps experiment loses cadence, which
the frame matching metric does not measure.

All SDR comparisons use a common display size of at most 480 pixels on the
long edge, bicubic scaling, limited-range yuv420p and monotonic nearest-luma
frame matching at the encoded rate. VMAF uses vmaf_v0.6.1. Alignment can
conceal motion loss and objective scores cannot establish text readability,
color, audio sync or subjective quality. HDR is not scored. The reference
itself was previously encoded, so these results cannot measure loss against
the camera original. Review the raw metrics together.

## Reproduce

Use an authorized local reference and a private bindings file outside the
repository. Each entry has a local path, reference classification
(`local_original`, `local_current`, `derived_expanded` or `synthetic`) and an
optional opaque revision hash. Never commit paths or source identifiers.

```sh
python tools/qoe_rd_benchmark.py --bindings PRIVATE_BINDINGS --limit 4 --repeats 3
python tools/qoe_stress_profile.py --timeout 120
swiftc -parse-as-library tools/qoe_native_frame_probe.swift -o /tmp/qoe-frame-probe
/tmp/qoe-frame-probe PRIVATE_LOCAL_PROXY
```

The runner limits source size to 1 GiB, compares at most three seconds,
runs variants sequentially and caps output. Local originals can be located
without network access by selecting candidates with `tools/qoe_select_photos.py`
and running `tools/qoe_stage_probe.py` on batches of at most 12. Both require
a private directory; the signed probe does not request permission, install an
app, export originals or enable network access. Its output contains private
local paths and must stay private. A local current representation, if explicitly
requested by setting `allow_current`, must be labeled `local_current`.
The selector's category labels are unverified metadata hints.

The stress profiler runs the existing 256-source synthetic test in a bounded
process group. At 105 s it had completed 94 picture encodes; it did not
complete within 120 s. This is an unresolved test, not a pass. The sample
shows ongoing work, not proof that the test will eventually pass. It does not
exercise production footage or cloud retrieval.

## Qualification and next work

40 focused Python tests, 7 workspace browser cases and 26 Swift tests passed. An isolated signed native
agent prepared one local Expanded proxy in 4.09 s and reopened its cache in
1.9 ms; these are readiness times, not first presented frames.

The candidate five-workspace HTML, with read-only production search and an
isolated local-only preview broker, presented the sample in headless Chromium.
Two unpaired observations were 7.61 s and 1.53 s; cache and scheduling were not
controlled. The actual registered MCP tools and widget in a simulated Chromium
host presented a frame in 2.10 s and replayed in 72.7 ms with no new chunk calls.
These are not ChatGPT iOS measurements. A standalone AVFoundation diagnostic
decoded a frame from the derived Expanded proxy in 252 ms; it does not measure
native Companion UI presentation or source acquisition.

A read-only production snapshot showed no running analysis records, 11 active
native leases, and no unfinished Handoff jobs. This does not establish
performance under indexing or workforce contention. No correlated historical
trace was available to attribute the 65.22 s observation. Original
reference coverage, motion/text/color/audio review, HDR, stress completion,
production indexing and Handoff workload attribution, authorized cloud
acquisition and actual ChatGPT iOS acceptance remain open.

The report contains actionable quality worklist entries. Collect matched local
originals and evaluate CRF 26 against Standard before considering a versioned
profile change. Keep the existing playback, privacy, cache and release gates.
Do not infer production approval from benchmark results.

The running bridge image tag names 1f8aca8, but its OCI revision label names
c079d36. The running MCP and preview modules match 1f8aca8; the server differs
by one CORS middleware line. No deployment or image was changed.

## Rollback

No runtime or profile was activated. Revert this candidate's benchmark tools,
opt-in probe and documentation if needed; the default Swift build does not
compile the probe entry point. Existing production representations and cache
identities are unaffected.
