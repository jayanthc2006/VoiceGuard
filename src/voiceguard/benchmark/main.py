"""CLI entry point for the VoiceGuard M3.2 Load Generator & Benchmark Harness."""

import argparse
import asyncio
import sys
from collections.abc import Sequence

from voiceguard.benchmark.models import BenchmarkConfig
from voiceguard.benchmark.runner import BenchmarkRunner
from voiceguard.workload import PROFILES


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser for `python -m voiceguard.benchmark`."""
    parser = argparse.ArgumentParser(
        prog="python -m voiceguard.benchmark",
        description="VoiceGuard M3.2 Load Generator & Benchmark Harness.",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="Target VoiceGuard API base URL (default: http://127.0.0.1:8000).",
    )
    parser.add_argument(
        "--profile",
        default="quick_smoke",
        choices=sorted(PROFILES.keys()),
        help="Named M3.1 workload profile (ignored when --dataset-dir is provided).",
    )
    parser.add_argument(
        "--dataset-dir",
        default=None,
        help="Optional directory containing M3.1 manifest.json and scenarios.jsonl.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Optional deterministic seed override for generated workload profiles.",
    )
    parser.add_argument(
        "--pacing-mode",
        choices=["unpaced", "paced"],
        default="unpaced",
        help="Submission pacing mode: unpaced (max concurrency) or paced (arrival-rate).",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=16,
        help="Maximum concurrent in-flight call submission tasks (default: 16).",
    )
    parser.add_argument(
        "--event-time-scale",
        type=float,
        default=0.0,
        help="Time-scaling factor applied to inter-event offsets in paced mode (default: 0.0).",
    )
    parser.add_argument(
        "--request-timeout-seconds",
        type=float,
        default=15.0,
        help="Per-request HTTP timeout in seconds (default: 15.0).",
    )
    parser.add_argument(
        "--poll-interval-ms",
        type=int,
        default=100,
        help="Interval between /audit drain poll cycles in milliseconds (default: 100).",
    )
    parser.add_argument(
        "--drain-timeout-seconds",
        type=float,
        default=60.0,
        help="Maximum seconds to wait for async worker draining after ingestion (default: 60.0).",
    )
    parser.add_argument(
        "--wait-ready-seconds",
        type=float,
        default=30.0,
        help="Maximum seconds to wait for GET /ready before starting (0 to skip; default: 30.0).",
    )
    parser.add_argument(
        "--reconcile-wait-seconds",
        type=float,
        default=0.0,
        help="Optional wait in seconds before calling /reconcile on gap scenarios (default: 0.0).",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Directory to write summary.json and raw_samples.jsonl (default: system temp dir).",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help="Optional explicit run identifier (max 30 chars).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, execute the benchmark run, and print a concise summary."""
    args = build_parser().parse_args(argv)
    config = BenchmarkConfig(
        base_url=args.base_url,
        profile_name=None if args.dataset_dir else args.profile,
        dataset_dir=args.dataset_dir,
        seed=args.seed,
        pacing_mode=args.pacing_mode,
        max_concurrency=args.max_concurrency,
        event_time_scale=args.event_time_scale,
        request_timeout_seconds=args.request_timeout_seconds,
        poll_interval_ms=args.poll_interval_ms,
        drain_timeout_seconds=args.drain_timeout_seconds,
        wait_ready_seconds=args.wait_ready_seconds,
        reconcile_wait_seconds=args.reconcile_wait_seconds,
        output_dir=args.output_dir,
        run_id=args.run_id,
    )
    runner = BenchmarkRunner(config)
    summary, output_dir = asyncio.run(runner.run())

    sc = summary.scoring
    print(f"VoiceGuard Benchmark Run: {summary.run_id}")
    print(
        f"  Profile: {summary.profile_name} | Pacing: {summary.pacing_mode} | "
        f"Seed: {summary.seed}"
    )
    print(
        f"  Scenarios: {sc.completed_scenarios}/{sc.attempted_scenarios} completed "
        f"(timed_out={sc.timed_out_scenarios}, error={sc.error_scenarios}, "
        f"skipped={sc.skipped_scenarios})"
    )
    print(
        f"  Throughput: req={summary.request_throughput_rps} req/s | "
        f"evaluated={summary.evaluated_event_throughput_eps} ev/s | "
        f"terminal={summary.terminal_event_throughput_eps} ev/s"
    )
    print(
        f"  Latency p95 (ms): ingest={summary.ingest_latency.p95_ms} | "
        f"call_e2e={summary.call_e2e_latency.p95_ms} | "
        f"queue_drain={summary.queue_drain_latency.p95_ms}"
    )
    print(
        f"  Quality: accuracy={sc.accuracy} | macro_f1={sc.macro_f1} | "
        f"critical_deny_to_allow_misses={sc.critical_deny_to_allow_misses}"
    )
    print(f"  Artifacts: {output_dir}")
    return 0 if (sc.timed_out_scenarios == 0 and sc.error_scenarios == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
