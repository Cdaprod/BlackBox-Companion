# RES-01 — Resource engineering

Status: RES-01A read-only discovery only. #64 / QOS milestone 13 is independent of #63 / QOE milestone 12. No external tier is active or required.

## Discovery, 2026-12-30

- Host: Apple Silicon, 16 GiB RAM, 8 logical CPUs. Memory pressure snapshot reported 41% free; encrypted swap 10,240 MiB total, 9,189.88 MiB used. This is a snapshot, not proof of pressure during the render.
- Disk Utility reported no external physical disks. USB and Thunderbolt buses were present; no authorized 1 TB volume, identity, filesystem, encryption or free capacity could be verified. The proposed USB flash drive was not qualified. Internal data volume reported about 20 GiB available.
- Docker Desktop reported 8 CPUs and about 7.65 GiB guest memory. Bridge container has no explicit memory or memory-swap limit. Qdrant and query Ollama each have 1 GiB limits. No VM, swap, mount, storage or container settings were changed.
- Docker stats were a point-in-time observation, not a controlled workload baseline. Measure host and guest pressure, I/O and queue time during matched work before recommending any adapter or setting.
- Existing 256-source synthetic test timed out at 120 s. The renderer iterates cuts and invokes encoding, probing, hashing and audio operations serially. Instrument per-process duration and resource usage before attributing the timeout to memory. Preserve all assertions.

The bounded 45 s repeat also timed out: at 30 s, 27 picture encodes, 54 checked probes, 26 copies and 26 other captures had completed. Child CPU totaled 63.6 s over the run. Counts do not establish a memory bottleneck or full completion.

## Next gates

1. Complete bounded internal-only profiling and establish matching workload measurements. Reuse PERF-01 telemetry and existing reservations.
2. When an owner-authorized external volume is present, verify identity, mount generation, filesystem, free space and guest visibility. Measure bounded I/O only on authorized scratch. Do not format or relocate data.
3. Evaluate adapter, reservation and failure contracts before implementing optional scratch/spill. Keep original media and authoritative databases in place. Any Docker reconfiguration or production activation requires separate authorization.
4. Compare identical workloads with QoE and resource measurements. Reject material playback regressions; test removal, stale reservations and bounded fallback.

## Stress attribution increment

The existing profiler now measures completed stage wall time, counts failures,
and reports bounded p50/p95 samples without recording source paths. Run
`python tools/qoe_stress_profile.py --timeout 30` in the project environment.
The 30-second synthetic run timed out. At its 15-second snapshot, 11 picture
encodes took 1.34 s total, 66 picture fidelity samples took 5.07 s, 11 frame
hash checks took 0.77 s, and 22 probes took 1.50 s. The sample stage p95 was
96 ms. Child CPU totaled 40.2 s for the run. Durations are sums of observed
stage calls, not an end-to-end latency decomposition; other work is not timed.
The profiler adds overhead and the snapshot covers only completed calls.

This points to repeated fidelity sampling as a significant measured cost in
this fixture. Investigate reuse or batching of equivalent decoded samples
under the existing source revision and authorization checks. Preserve every
fidelity check and test assertion; no renderer change or memory exhaustion
claim follows from this observation.

## Render-local picture sample reuse candidate

The incremental renderer reuses decoded picture samples keyed by verified
content SHA-256, sample time and canvas dimensions. Source resolution,
authorization and cancellation checks still run for each source and on cache
access. The cache is render-local, bounded to 2 MiB of sample payload and
128 entries; it does not retain originals. Encoded parts are hashed before
reuse. Audio and final fidelity checks are unchanged.

One matched 60-second synthetic observation per revision, with periodic stack
dumps enabled, reached 27 picture encodes at 30 seconds on 77205aa and 33
with the candidate. The candidate recorded 126 cache hits and 72 misses by
30 seconds. At 45 seconds the respective counts were 40 and 53. Both runs
timed out at 60 seconds; these are progress observations, not full completion
or a general production speedup. A separate long run exited with signal 11
at the first periodic dump (~30 s); causation is unproven. Periodic dumps
are now opt-in, with fatal traceback diagnostics retained.

The subsequent matched 300-second runs used the same profiler with periodic
dumps disabled. The candidate completed the full 256-source test in 198.7 s
(267.1 s child CPU); the 77205aa baseline timed out at 300 s (420.3 s child
CPU), with 246 picture encodes at its last 285 s snapshot. This is one run
per revision, not an exact completion-time speedup. The candidate's 195 s
snapshot recorded 1,458 hits and 72 misses. The synthetic fixture repeats
three physical sources, so unique-source workloads may not benefit.
See [raw benchmark](qoe-fidelity-cache-benchmark.json) for conditions,
per-stage observations and source identities. No production activation.

A separate decode-only check on eight distinct synthetic clips compared 24
samples byte-for-byte, including timestamps: all matched. With no cache hits,
the measured decode calls took 1.393 s cached versus 1.395 s uncached. This
does not measure full-render hashing overhead or establish a general latency
benefit for unique footage.
