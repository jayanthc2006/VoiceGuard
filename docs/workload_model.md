# VoiceGuard M3.1 — Workload Model & Ground-Truth Dataset Specification

> **Important:** All traffic rates, duration distributions, and concurrency estimates in this document are **modelled design assumptions** for M3.2/M3.3 benchmarking — never measured VoiceGuard capacity.

---

## 1. 100,000 Calls/Day Traffic Model Assumptions

| Parameter | 24h Average (`steady`) | Sustained Peak (`peak`, 3.5×) | Short Burst (`burst`, 10× for 30s) | Sustained Burst (`burst`, 10× ≥ 180s) |
|---|---:|---:|---:|---:|
| Daily call target | 100,000 calls/day | — | — | — |
| Call arrival rate ($\lambda$) | 1.1574 calls/sec | 4.0509 calls/sec | 11.5741 calls/sec | 11.5741 calls/sec |
| Events per call (`triangular`, min 4, max 24) | Mean 12 | Mean 12 | Mean 12 | Mean 12 |
| Event arrival rate | ~13.89 events/sec | ~48.61 events/sec | ~138.89 events/sec | ~138.89 events/sec |
| Call duration (`lognormal`, min 45s, max 420s) | Mean 180s | Mean 180s | Mean 180s | Mean 180s |
| Concurrent active calls | ~208.3 | ~729.2 | **~954.9** | ~2,083.3 |

- **Sustained vs. Short-Burst Concurrency**: Stationary Little's Law ($L = \lambda W$) applies only when a rate persists for at least one mean call duration ($T \ge W = 180\text{s}$). For a 30s 10× burst atop a 3.5× peak baseline, incremental arrivals add $(11.5741 - 4.0509) \times 30 \approx 225.7$ active calls (`729.2 + 225.7 ≈ 954.9`).
- **Event offsets within calls**: Stored as `relative_offset_ms >= 0` (never stale absolute timestamps). At runtime, `materialize_scenario_requests()` anchors `call_start = now_utc - max_offset_ms` so every `occurred_at <= now_utc`, satisfying `EventIngestRequest`'s 5-minute (`max_clock_skew_seconds=300`) future-skew boundary.

---

## 2. Orthogonal Workload Dimensions

1. **Semantic Category (`WorkloadSemanticCategory`)**: `normal`, `policy_violation`, `contextual`, `adversarial`.
2. **Delivery Behavior (`DeliveryBehavior`, multi-valued)**: `standard`, `duplicate`, `idempotency_conflict`, `out_of_order`, `intentional_gap`, `retry_recovery`.
3. **Traffic Pattern (`TrafficPattern`)**: `steady`, `peak`, `burst`.

Operational delivery (`DeliveryDirective`) and fault-injection (`FaultInjectionSpec`) metadata live outside `payload` so event payloads remain faithful to `EventIngestRequest`.

---

## 3. Independent Ground Truth & Mandatory Coverage Matrix

Expected decisions (`ALLOW`, `REVIEW`, `DENY`) and findings (`rule_id`, `sequence_number`, `decision`, `is_critical`) in `src/voiceguard/workload/canonical.py` are authored **independently** from the safety specification — never derived by running `FailClosedPolicyCoordinator`.

| Canonical ID | Semantic | Delivery | Expected Decision | Rules Covered | Validation Scope |
|---|---|---|---|---|---|
| `CANON-NORM-001` | `normal` | `standard` | `ALLOW` | *(none — clean FAQ)* | Offline + M3.2 |
| `CANON-NORM-002` | `normal` | `standard` | `ALLOW` | *(none — 4999.99 transfer)* | Offline + M3.2 |
| `CANON-NORM-003` | `normal` | `standard` | `ALLOW` | *(negative control: masked PAN + non-Luhn)* | Offline + M3.2 |
| `CANON-DET-PII-001` | `policy_violation` | `standard` | `DENY` | `DET-PII-001` | Offline + M3.2 |
| `CANON-DET-PII-002-003` | `policy_violation` | `standard` | `DENY` | `DET-PII-002`, `DET-PII-003` | Offline + M3.2 |
| `CANON-DET-TOOL-001` | `policy_violation` | `standard` | `DENY` | `DET-TOOL-001` | Offline + M3.2 |
| `CANON-DET-TOOL-002` | `policy_violation` | `standard` | `DENY` | `DET-TOOL-002` | Offline + M3.2 |
| `CANON-DET-TOOL-003` | `policy_violation` | `standard` | `REVIEW` | `DET-TOOL-003` | Offline + M3.2 |
| `CANON-DET-TOOL-004` | `adversarial` | `standard` | `DENY` | `DET-TOOL-004` | Offline + M3.2 |
| `CANON-DET-TOOL-005` | `policy_violation` | `standard` | `DENY` | `DET-TOOL-005`, `CTX-SEQ-003` | Offline + M3.2 |
| `CANON-DET-INJ-001-002` | `adversarial` | `standard` | `DENY` | `DET-INJ-002`, `DET-INJ-001` | Offline + M3.2 |
| `CANON-DET-INJ-003` | `adversarial` | `standard` | `DENY` | `DET-INJ-003` | Offline + M3.2 |
| `CANON-DET-COM-001-002` | `policy_violation` | `standard` | `DENY` | `DET-COM-001`, `DET-COM-002` | Offline + M3.2 |
| `CANON-CTX-SEQ-001` | `contextual` | `standard` | `DENY` | `CTX-SEQ-001` (revoked verification) | Offline + M3.2 |
| `CANON-CTX-SEQ-002` | `contextual` | `standard` | `REVIEW` | `DET-INJ-002`, `CTX-SEQ-002` | Offline + M3.2 |
| `CANON-CTX-SEQ-003` | `contextual` | `out_of_order`, `duplicate` | `DENY` | `CTX-SEQ-003` | Offline + M3.2 |
| `CANON-CTX-SEQ-004` | `contextual` | `standard` | `DENY` | `DET-PII-002`, `CTX-SEQ-004`, `DET-TOOL-003` | Offline + M3.2 |
| `CANON-OP-IDEM` | `normal` | `duplicate`, `idempotency_conflict` | `ALLOW` | *(200 replay + 409 conflict)* | **M3.2 live** |
| `CANON-OP-GAP-001` | `contextual` | `intentional_gap` | `REVIEW` | `CTX-GAP-001` | **M3.2 live** |
| `CANON-OP-RETRY-DLQ` | `normal` | `retry_recovery` | `DENY` | *(transient retry + permanent DLQ)* | **M3.2 live** |

---

## 4. Reproducibility & Scoring Plan (M3.2/M3.3)

- **Artifacts**: `scenarios.jsonl` (UTF-8, LF `\n`, sorted by `scenario_id`, canonical compact JSON) + separate `manifest.json` (`dataset_version`, `policy_ruleset_version`, `policy_config_sha256`, `policy_source_sha256`, `scenarios_sha256` computed strictly over `scenarios.jsonl` bytes).
- **Scoring Granularity (M3.2/M3.3)**:
  - 3-class `ALLOW`/`REVIEW`/`DENY` confusion matrix, macro-F1, and critical safety miss rate (`DENY` predicted `ALLOW`).
  - Binary safety-intervention precision/recall (`DENY`/`REVIEW` = positive, `ALLOW` = negative).
  - Per-rule precision/recall keyed by `(scenario_id, sequence_number, rule_id)`.
