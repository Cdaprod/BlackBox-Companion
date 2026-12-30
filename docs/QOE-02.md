# QOE-02: workload attribution and bounded encoder wakeup

## Scope and baseline

Qualification baseline: ecaa0ed on integration/shared-proxy-five-workspaces.
Production remains 1f8aca8. No production activation, cloud retrieval, profile
change, quota change or original export was performed. QOE-01 remains partially
qualified: see QOE-01.md for outstanding gates.

## Reproduce

From the integration checkout:

```sh
python tools/qoe_workload_benchmark.py --baseline-ref ecaa0ed --repeats 5
```

The runner uses a deterministic synthetic 640x360 clip, alternates baseline
and candidate order, and runs five idle, five bounded FFmpeg load and five
three-request batches per side. Pass --source for an authorized local file of
at least three seconds; no network or PhotoKit access is performed. The source
hash, encoder hash, platform, sample counts and raw timings are recorded.
Resource counters cover the whole run; VM counters include other applications.
Child CPU and RSS are process accounting, not a measurement of total system
memory pressure. Disk block counters may be zero on macOS.

## Result and interpretation

The largest baseline stage under three simultaneous direct encoder calls was
queue delay (p95 436.6 ms, n=15). The candidate wakes on process exit rather
than polling the cancellation event every 50 ms. It retains the single encoder
slot, deadline, cancellation and disk reserve. Concurrent proxy readiness p95
was 617.86 ms baseline and 577.38 ms candidate; queue p95 was 396.0 ms in the
candidate. Idle p95 was 225.79 versus 171.47 ms (n=5); bounded FFmpeg load was
234.68 versus 192.16 ms (n=5). This is a small exploratory sample, not a
production latency distribution or a first-frame measurement. Direct concurrent
calls bypass the broker's single-flight deduplication. Differences include
normal system variation; no claim is made that this explains the historical
65.22 s playback or the 6.68/4.05 s source-path observations.

The report's fitness_task is a reviewable engineering task with evidence,
reproduction, constraints and qualification requirements. It does not authorize
activation. The existing Handoff checkpoint records the task and its outcome;
review it against the actual deployment checkout before scheduling a release.

## Perceptual and qualification limits

The included synthetic reference comparison measures Economy, Standard and
Expanded using the existing VMAF/SSIM/PSNR tool. It exercises the measurement
pipeline only. The reference is generated test footage, not a representative
original; scale and frame alignment affect scores. The previous derived
portrait comparison is in qoe-01-benchmark.json. Profiles were not changed.
Real authorized originals, motion/text/color/audio checks and HDR handling
remain required before perceptual optimization.

The 256-source render stress test exceeded 120 seconds and its process group
was stopped. Other QOE-01 tests were not weakened. The focused QoE, MCP and
proxy tests passed 35. The prior 128-source case passed in the earlier run.

This matrix does not establish PhotoKit or browser first-frame latency,
production indexing, local inference, actual Handoff worker contention,
cloud acquisition, or ChatGPT iOS behavior. The FFmpeg load is a bounded
synthetic workload, not a production render. Run matched real workloads under
existing authorization and collect end-to-end traces before release. Do not
increase retrieval quotas or infer missing measurements as success.

## Rollback

Revert the encoder wakeup change to restore the previous polling behavior;
there are no data migrations, profile changes or runtime activations in this
increment. Preserve the previous signed runtime and existing Proxy 2 gates.

## Isolated native observation and cloud gate

One signed staged agent (source 41290a5) prepared a local portrait proxy in
6.10 s and reopened the server cache in 1.8 ms. Native source resolution
reported 1.98 s, export 814 ms and bridge encoding 860 ms. These are
overlapping observations, not an additive breakdown. A second source required
network access and was not downloaded. This is not a matched baseline or a
browser first-frame measurement.

A read-only production ledger inspection, evaluated with the candidate protection rule,
found 970,976 bytes available after
the protected reserve, below the 8 MiB minimum. The earliest calculated
release was 2026-12-30 22:34:48 UTC, conditional on no further charges.
Production lacks the newer measurement table, so legacy conservative charges
remain intact. Recheck the live ledger before any authorized cloud attempt.
No quota or policy was changed.

## Additional bounded workload observations

`python tools/qoe_local_load.py --model qwen3.5:4b --baseline-ref ecaa0ed
--repeats 2` ran one local generation using an already installed model.
Generation overlapped 9.30 s of the 16.90 s benchmark window; it does not
identify which samples ran during inference. The model was no longer active
afterward. The wrapper refuses an active model or an uninstalled model and
never pulls one.

An isolated eight-source render test passed while a two-round paired benchmark
ran. Concurrent direct encoder p95 was 669.35 ms baseline and 496.36 ms
candidate, n=6 each. The test window includes setup and cleanup; exact
per-sample render overlap was not captured. This is synthetic media processed
by the existing render test, not a production render. Neither run establishes
production indexing or Handoff worker contention. The additional metrics are
exploratory and cannot authorize release.

## Handoff integration

The existing authenticated QoE summary now enriches each quality worklist
entry with its observed build revisions, reproduction route, bounded
investigation, expected objective, resource constraints and release gates.
Missing evidence produces a collection task, not a passing result. The
benchmark's fitness task is an engineering review packet; Handoff checkpoint
notes link it to this candidate. No Symphony execution or production approval
is inferred from a worklist entry.
