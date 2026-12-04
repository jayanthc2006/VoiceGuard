"""Deterministic dataset builder, canonical JSONL serialization, and manifest I/O."""

import hashlib
import json
import random
from collections import Counter
from pathlib import Path

from voiceguard.policy import DEFAULT_POLICY_CONFIG, compute_canonical_sha256
from voiceguard.workload.canonical import build_mandatory_canonical_scenarios
from voiceguard.workload.generators import generate_supplementary_scenarios
from voiceguard.workload.models import (
    DATASET_VERSION,
    POLICY_RULESET_VERSION,
    GroundTruthScenario,
    WorkloadDatasetManifest,
    WorkloadProfile,
)

_POLICY_SOURCE_FILES = (
    "contextual.py",
    "deterministic.py",
    "registry.py",
)


def compute_policy_source_sha256() -> str:
    """Compute SHA-256 over LF-normalized UTF-8 policy implementation source files."""
    policy_dir = Path(__file__).resolve().parents[1] / "policy"
    hasher = hashlib.sha256()
    for filename in sorted(_POLICY_SOURCE_FILES):
        raw_text = (policy_dir / filename).read_text(encoding="utf-8")
        normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
        hasher.update(filename.encode("utf-8"))
        hasher.update(b"\n")
        hasher.update(normalized.encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def serialize_scenarios_jsonl(scenarios: list[GroundTruthScenario]) -> bytes:
    """Serialize scenarios to canonical UTF-8 LF JSONL sorted stably by scenario_id."""
    ordered = sorted(scenarios, key=lambda s: s.scenario_id)
    lines = [
        json.dumps(
            scenario.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        for scenario in ordered
    ]
    text = "\n".join(lines) + ("\n" if lines else "")
    return text.encode("utf-8")


def build_dataset(
    profile: WorkloadProfile,
    *,
    seed: int | None = None,
) -> tuple[WorkloadDatasetManifest, list[GroundTruthScenario]]:
    """Build a reproducible ground-truth dataset and separate manifest for `profile`."""
    effective_profile = profile.model_copy(update={"seed": seed}) if seed is not None else profile
    rng = random.Random(effective_profile.seed)

    scenarios: list[GroundTruthScenario] = []
    if effective_profile.include_mandatory_set:
        scenarios.extend(build_mandatory_canonical_scenarios())
    if effective_profile.supplementary_count > 0:
        scenarios.extend(generate_supplementary_scenarios(effective_profile, rng))

    ordered = sorted(scenarios, key=lambda s: s.scenario_id)
    jsonl_bytes = serialize_scenarios_jsonl(ordered)
    scenarios_sha256 = hashlib.sha256(jsonl_bytes).hexdigest()

    sem_counts = Counter(s.semantic_category.value for s in ordered)
    deliv_counts = Counter(b.value for s in ordered for b in s.delivery_behaviors)
    dec_counts = Counter(s.expected_final_decision.value for s in ordered)

    manifest = WorkloadDatasetManifest(
        dataset_version=DATASET_VERSION,
        policy_ruleset_version=POLICY_RULESET_VERSION,
        policy_config_sha256=compute_canonical_sha256(DEFAULT_POLICY_CONFIG),
        policy_source_sha256=compute_policy_source_sha256(),
        profile_name=effective_profile.name,
        traffic_pattern=effective_profile.traffic_pattern,
        seed=effective_profile.seed,
        scenario_count=len(ordered),
        total_events=sum(len(s.events) for s in ordered),
        semantic_category_counts=dict(sorted(sem_counts.items())),
        delivery_behavior_counts=dict(sorted(deliv_counts.items())),
        expected_decision_counts=dict(sorted(dec_counts.items())),
        scenarios_filename="scenarios.jsonl",
        scenarios_sha256=scenarios_sha256,
    )
    return manifest, ordered


def write_dataset(
    output_dir: Path,
    manifest: WorkloadDatasetManifest,
    scenarios: list[GroundTruthScenario],
) -> tuple[Path, Path]:
    """Write separate `manifest.json` and canonical LF `scenarios.jsonl` to `output_dir`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    scenarios_path = output_dir / manifest.scenarios_filename
    manifest_path = output_dir / "manifest.json"

    jsonl_bytes = serialize_scenarios_jsonl(scenarios)
    actual_sha256 = hashlib.sha256(jsonl_bytes).hexdigest()
    if actual_sha256 != manifest.scenarios_sha256:
        raise ValueError(
            f"scenarios_sha256 mismatch: manifest={manifest.scenarios_sha256}, "
            f"actual={actual_sha256}"
        )

    scenarios_path.write_bytes(jsonl_bytes)
    manifest_text = (
        json.dumps(
            manifest.model_dump(mode="json"),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    manifest_path.write_bytes(manifest_text.encode("utf-8"))
    return manifest_path, scenarios_path


def load_dataset(input_dir: Path) -> tuple[WorkloadDatasetManifest, list[GroundTruthScenario]]:
    """Load and SHA-256-verify `manifest.json` and `scenarios.jsonl` from `input_dir`."""
    manifest_path = input_dir / "manifest.json"
    manifest = WorkloadDatasetManifest.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )

    scenarios_path = input_dir / manifest.scenarios_filename
    raw_bytes = scenarios_path.read_bytes()
    actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha256 != manifest.scenarios_sha256:
        raise ValueError(
            f"Dataset integrity check failed for {scenarios_path}: "
            f"expected {manifest.scenarios_sha256}, got {actual_sha256}"
        )

    scenarios = [
        GroundTruthScenario.model_validate_json(line)
        for line in raw_bytes.decode("utf-8").splitlines()
        if line.strip()
    ]
    if len(scenarios) != manifest.scenario_count:
        raise ValueError(
            f"Scenario count mismatch: manifest={manifest.scenario_count}, actual={len(scenarios)}"
        )
    return manifest, scenarios
