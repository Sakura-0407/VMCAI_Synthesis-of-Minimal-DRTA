"""Synthesize a DRTA with a configuration from the FAC journal experiments."""

import argparse
import ast
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from Min3RTA import build_min_3rta
from OnTheFly3RTA import build_onthefly_3rta
from Synthesis import synthesize_drta, validate_samples


# Construction, encoding, and whether to start at the witnessed lower bound.
METHODS = {
    "original": ("original", "quotient", False),
    "compatible-prefix": ("compatible", "prefix", False),
    "compatible-graph": ("compatible", "graph_path", False),
    "compatible-graph-lb": ("compatible", "graph_path", True),
    "dont-care-graph-lb": ("unknown", "graph_path", True),
}


def read_samples(path):
    names = {"positive_samples", "negative_samples"}
    samples = {}
    for statement in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    samples[target.id] = ast.literal_eval(statement.value)
    if samples.keys() != names:
        raise ValueError(f"{path} must define positive_samples and negative_samples")
    return samples["positive_samples"], samples["negative_samples"]


def synthesize(path, method, timeout_ms):
    positive, negative = read_samples(path)
    policy, encoding, lower_bound = METHODS[method]
    if policy == "original":
        _, graph = build_min_3rta(positive, negative, "original", "forward", 0, validate=False)
    else:
        _, graph = build_onthefly_3rta(positive, negative, policy, validate=False)
    model, transitions = synthesize_drta(
        graph, positive, negative, encoding_mode=encoding,
        graph_search_policy="witness_anchor" if encoding == "graph_path" else None,
        use_graph_lower_bound=lower_bound, lower_bound_cap=4,
        eliminate_unknown_colors=policy != "original",
        run_verification=False, timeout_ms=timeout_ms,
    )
    validate_samples(transitions, model["accepting_states"], positive, negative, graph.alphabet)
    return {
        "method": method,
        "initial_state": model["initial_state"],
        "states": model["final_states"],
        "accepting_states": model["accepting_states"],
        "transitions": model["transitions"],
        "samples_replayed": len(positive) + len(negative),
        "intermediate_nodes": len(graph.nodes),
        "intermediate_edges": len(graph.edge_labels),
        "search_start": model["state_search_start"],
        "candidate_checks": [
            {key: attempt[key] for key in ("states", "status", "constraints", "variables")}
            for attempt in model["attempts"]
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path, help="a Python-format benchmark file")
    parser.add_argument("--method", choices=METHODS, default="compatible-graph-lb")
    parser.add_argument("--timeout-ms", type=int, default=30000, help="Z3 timeout per candidate")
    args = parser.parse_args()
    if args.timeout_ms < 1:
        parser.error("--timeout-ms must be positive")
    with redirect_stdout(sys.stderr):
        result = synthesize(args.samples, args.method, args.timeout_ms)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
