"""Experimental, sample-consistent compatibility merging for 3DRTAs.

Modes: strict (equal residual structure), compatible (equal three-valued labels,
complementary transitions), unknown (also completes '?' labels).
Greedy modes do not preserve a general state-minimality guarantee. Original
TAPTA provenance is retained for comparison with unconstrained synthesis.
"""
from collections import deque
from dataclasses import dataclass
import argparse
import json
import math
import random
import time
from pathlib import Path
import runpy


class MergeConflict(ValueError):
    pass


def region_of(delay):
    delay = float(delay)
    if not math.isfinite(delay) or delay < 0:
        raise ValueError("Delay must be finite and nonnegative")
    floor = math.floor(delay)
    return (floor, floor, True, True) if delay == floor else (floor, floor + 1, False, False)


def contains(region, delay):
    lo, hi, lc, hc = region
    return (delay >= lo if lc else delay > lo) and (delay <= hi if hc else delay < hi)


def overlaps(left, right):
    lo, hi = max(left[0], right[0]), min(left[1], right[1])
    return lo < hi or (lo == hi and contains(left, lo) and contains(right, lo))


def join_labels(left, right, mode):
    if left == right:
        return left
    if mode == "unknown" and "?" in (left, right):
        return right if left == "?" else left
    raise MergeConflict(f"Label conflict: {left} versus {right}")


@dataclass
class Automaton:
    labels: dict
    edges: dict
    members: dict
    root: int = 0

    def classify(self, word):
        state, path = self.root, [self.root]
        for symbol, delay in word:
            target = self.edges[state].get((symbol, region_of(delay)))
            if target is None:
                return "?", path
            state = target
            path.append(state)
        return self.labels[state], path

    def verify(self, positive, negative):
        for expected, words in [("+", positive), ("-", negative)]:
            for word in words:
                actual, _ = self.classify(word)
                if actual != expected:
                    raise MergeConflict(f"Sample changed: {word!r}, expected {expected}, got {actual}")

    def check_determinism(self):
        for state, transitions in self.edges.items():
            items = list(transitions.items())
            for i, ((symbol, guard), target) in enumerate(items):
                for (other_symbol, other_guard), other_target in items[i + 1:]:
                    if symbol == other_symbol and overlaps(guard, other_guard) and target != other_target:
                        raise MergeConflict(f"Overlapping guards from state {state}")


def build_tapta(positive, negative, validate=True):
    labels, edges, members = {0: "?"}, {0: {}}, {0: {0}}
    for expected, words in [("+", positive), ("-", negative)]:
        for word in words:
            state = 0
            for symbol, delay in word:
                if not isinstance(symbol, str) or not symbol:
                    raise ValueError("Symbols must be nonempty strings")
                key = (symbol, region_of(delay))
                if key not in edges[state]:
                    child = len(labels)
                    labels[child], edges[child], members[child] = "?", {}, {child}
                    edges[state][key] = child
                state = edges[state][key]
            labels[state] = join_labels(labels[state], expected, "unknown")
    graph = Automaton(labels, edges, members)
    if validate:
        graph.verify(positive, negative)
    return graph


def exact_compress(tree):
    """Bottom-up equal-signature compression of the freshly built prefix tree."""
    signatures, representative = {}, {}
    for state in sorted(tree.labels, reverse=True):
        outgoing = tuple(sorted((symbol, guard, representative[target])
                                for (symbol, guard), target in tree.edges[state].items()))
        signature = (tree.labels[state], outgoing)
        representative[state] = signatures.setdefault(signature, state)
    members = {rep: set() for rep in set(representative.values())}
    for state, rep in representative.items():
        members[rep].update(tree.members[state])
    return Automaton(
        {rep: tree.labels[rep] for rep in members},
        {rep: {key: representative[target] for key, target in tree.edges[rep].items()} for rep in members},
        members, representative[tree.root])


def try_merge(graph, left, right, mode):
    """Build a candidate quotient; failure leaves graph completely unchanged.

All guards originate from one common atomic partition. Therefore overlapping
guards have identical keys. Arbitrary existing interval graphs must be refined
to that partition before using this algorithm.
"""
    if mode not in {"compatible", "unknown"}:
        raise ValueError("try_merge requires compatible or unknown mode")
    parent = {state: state for state in graph.labels}
    labels = dict(graph.labels)

    def find(state):
        while parent[state] != state:
            parent[state] = parent[parent[state]]
            state = parent[state]
        return state

    pending = deque([(left, right)])
    while pending:
        p, q = map(find, pending.popleft())
        if p == q:
            continue
        label = join_labels(labels[p], labels[q], mode)
        keep, remove = min(p, q), max(p, q)
        parent[remove], labels[keep] = keep, label
        # Recompute all combined outgoing buckets after each union. A bucket
        # with distinct targets forces those targets to merge recursively.
        buckets = {}
        for source, transitions in graph.edges.items():
            for key, target in transitions.items():
                bucket = (find(source), key)
                target = find(target)
                if bucket in buckets and find(buckets[bucket]) != target:
                    pending.append((buckets[bucket], target))
                else:
                    buckets[bucket] = target
    representatives = {find(state) for state in graph.labels}
    members = {state: set() for state in representatives}
    edges = {state: {} for state in representatives}
    for state in graph.labels:
        members[find(state)].update(graph.members[state])
        for key, target in graph.edges[state].items():
            source, target = find(state), find(target)
            if key in edges[source] and edges[source][key] != target:
                raise MergeConflict("Unresolved transition conflict")
            edges[source][key] = target
    candidate = Automaton({state: labels[state] for state in representatives}, edges, members, find(graph.root))
    candidate.check_determinism()
    return candidate


def greedy_merge(graph, positive, negative, mode, merge_order="forward", seed=0):
    history = []
    rng = random.Random(seed)
    while True:
        states = sorted(graph.labels)
        pairs = [(p, q) for i, p in enumerate(states) for q in states[i + 1:]]
        # Deterministic heuristic: process non-root pairs first, then root pairs.
        pairs.sort(key=lambda pair: (graph.root in pair, pair))
        if merge_order == "reverse":
            pairs.reverse()
        elif merge_order == "random":
            rng.shuffle(pairs)
        for p, q in pairs:
            try:
                candidate = try_merge(graph, p, q, mode)
                candidate.verify(positive, negative)
            except MergeConflict:
                continue
            history.append({"pair": [p, q], "before": len(graph.labels), "after": len(candidate.labels)})
            graph = candidate
            break
        else:
            return graph, history


def construct(positive, negative, mode="compatible", merge_order="forward", seed=0):
    if mode not in {"tapta", "strict", "compatible", "unknown"}:
        raise ValueError(f"Unknown merge mode: {mode}")
    if merge_order not in {"forward", "reverse", "random"}:
        raise ValueError(f"Unknown merge order: {merge_order}")
    started = time.perf_counter()
    tree = build_tapta(positive, negative)
    graph = exact_compress(tree)
    strict_size = len(graph.labels)
    history = []
    if mode == "tapta":
        graph = tree
    elif mode != "strict":
        graph, history = greedy_merge(graph, positive, negative, mode, merge_order, seed)
    graph.verify(positive, negative)
    metadata = {"mode": mode, "tapta_states": len(tree.labels), "strict_states": strict_size,
                "result_states": len(graph.labels), "merge_history": history,
                "all_samples_correct": True, "preserves_three_valued_function": mode in {"tapta", "strict"},
                "merge_order": merge_order, "seed": seed, "construction_seconds": time.perf_counter() - started}
    return graph, tree, metadata


def build_aggressive_3rta(positive_samples, negative_samples, merge_mode="compatible", merge_order="forward", seed=0):
    """Adapter matching Min3RTA.build_min_3rta's two-object return interface."""
    from Min3RTA import Min3RTA, convert_to_3DRTA
    from tAPTA import Region
    graph, original, metadata = construct(positive_samples, negative_samples, merge_mode, merge_order, seed)
    model = Min3RTA()
    ordered = [graph.root] + sorted(set(graph.labels) - {graph.root})
    renumber = {}
    for state in ordered:
        label = graph.labels[state]
        renumber[state] = model.create_node(is_accepting=label == "+", is_rejecting=label == "-")
    provenance = {}
    for state in ordered:
        source = model.nodes[renumber[state]]
        provenance[source.id] = sorted(graph.members[state])
        source.is_merged = len(graph.members[state]) > 1
        for (symbol, guard), target in sorted(graph.edges[state].items()):
            source.add_transition(symbol, Region(*guard), model.nodes[renumber[target]])
    model.positive_samples, model.negative_samples = positive_samples, negative_samples
    model.original_tapta, model.merge_metadata, model.prefix_provenance = original, metadata, provenance
    model.quotient_graph = graph
    drta = convert_to_3DRTA(model)
    # Track representatives reached by multiple original prefixes explicitly.
    drta.registered_nodes = [state for state, prefixes in provenance.items() if len(prefixes) > 1]
    drta.merge_metadata, drta.prefix_provenance = metadata, provenance
    # A compatibility quotient alone loses which labels/edges belong to which
    # sample prefixes. Preserve that information for the prefix encoder.
    drta.original_tapta = original
    group_of = {prefix: node for node, prefixes in provenance.items() for prefix in prefixes}
    drta.edge_provenance = [
        {"source_prefix": source, "target_prefix": target, "symbol": symbol,
         "region": guard, "source_group": group_of[source], "target_group": group_of[target]}
        for source, transitions in original.edges.items()
        for (symbol, guard), target in sorted(transitions.items())]
    return model, drta


def export_dict(graph, metadata, positive, negative):
    return {**metadata, "initial_state": graph.root,
            "states": [{"id": state, "label": graph.labels[state], "original_prefix_nodes": sorted(graph.members[state])}
                       for state in sorted(graph.labels)],
            "transitions": [{"source": source, "symbol": symbol, "region": guard, "target": target}
                            for source in sorted(graph.edges)
                            for (symbol, guard), target in sorted(graph.edges[source].items())],
            "samples": [{"input": word, "expected": expected, "actual": graph.classify(word)[0],
                         "path": graph.classify(word)[1]} for expected, words in [("+", positive), ("-", negative)] for word in words]}


def solve_with_upstream(positive, negative, merge_mode="compatible", node_color_mode="registered",
                        certify_minimal=False, timeout_ms=10000, encoding_mode="auto"):
    """Run the integrated, independently validated encoder on the new quotient."""
    from Synthesis import synthesize_drta
    _, drta = build_aggressive_3rta(positive, negative, merge_mode)
    report, _ = synthesize_drta(drta, positive, negative, node_color_mode, timeout_ms, certify_minimal,
                               encoding_mode=encoding_mode)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("sample_file", type=Path)
    parser.add_argument("--merge-mode", choices=["tapta", "strict", "compatible", "unknown"], default="compatible")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--solve", action="store_true", help="Also run the upstream encoder and verify its optimized DRTA")
    parser.add_argument("--color-mode", choices=["registered", "onehot"], default="registered")
    parser.add_argument("--certify-minimal", action="store_true")
    parser.add_argument("--encoding-mode", choices=["auto", "quotient", "prefix", "graph", "edge", "graph_path"], default="auto")
    args = parser.parse_args()
    data = runpy.run_path(str(args.sample_file.resolve()))
    positive, negative = data["positive_samples"], data["negative_samples"]
    graph, _, metadata = construct(positive, negative, args.merge_mode)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(export_dict(graph, metadata, positive, negative), ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    print("Saved:", args.output.resolve())
    if args.solve:
        result = solve_with_upstream(positive, negative, args.merge_mode, args.color_mode, args.certify_minimal,
                                     encoding_mode=args.encoding_mode)
        solver_output = args.output.with_name(args.output.stem + "_solver.json")
        solver_output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Final states:", result["final_states"])
        print("Sample verification:", result["verification"])
        print("Solver result saved:", solver_output.resolve())
