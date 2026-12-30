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
