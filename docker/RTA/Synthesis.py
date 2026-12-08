"""Validated 3DRTA encoding and optional independent sample-minimum certification."""
import math
import time
import z3
from Encoding import Encoding
from Compatibility3RTA import contains, overlaps, MergeConflict


def parse_guard(text):
    text = text.replace(" ", "")
    lower, upper = text[1:-1].split(",")
    def number(value):
        return math.inf if value in {"inf", "∞"} else float(value)
    return number(lower), number(upper), text.startswith("["), text.endswith("]")


def model_transitions(encoder, model):
    transitions = {}
    names = []
    if hasattr(encoder, "transition_targets"):
        for (symbol, guard, source), variable in encoder.transition_targets.items():
            target = model.eval(variable, model_completion=True).as_long()
            if target not in range(encoder.n_colors):
                raise MergeConflict("Binary table model contains an out-of-range target")
            transitions.setdefault((source, str(symbol)), {}).setdefault(target, []).append(parse_guard(guard))
            # The established postprocessor consumes these textual edge names;
            # no Boolean variables are created for the relation views.
            names.append(f"trans_{symbol}_{guard}_{source}_{target}")
        return transitions, names
    for name, var in encoder.variables.items():
        if name.startswith("trans_") and z3.is_true(model.eval(var, model_completion=True)):
            parts = name.split("_")
            source, target = map(int, parts[-2:])
            symbol, guard = parts[1], parse_guard("_".join(parts[2:-2]))
            transitions.setdefault((source, symbol), {}).setdefault(target, []).append(guard)
            names.append(name)
    return transitions, names


def target_at(transitions, source, symbol, delay):
    targets = {target for target, guards in transitions.get((source, str(symbol)), {}).items()
               if any(contains(guard, delay) for guard in guards)}
    if len(targets) > 1:
        raise MergeConflict(f"Nondeterminism at {source}/{symbol}/{delay}: {targets}")
    return next(iter(targets)) if targets else None


def run_word(word, transitions, accepting, alphabet):
    state, path = 0, [0]
    for symbol, delay in word:
        target = target_at(transitions, state, alphabet[symbol], delay)
        if target is None:
            raise MergeConflict(f"Sample has no transition: {word!r}, prefix path {path}")
        state = target
        path.append(state)
    return {"accepted": state in accepting, "path": path,
            "reason": "reached accepting state" if state in accepting else "reached rejecting state"}


def validate_samples(transitions, accepting, positive, negative, alphabet):
    samples = []
    for expected, words in [("+", positive), ("-", negative)]:
        for word in words:
            actual = run_word(word, transitions, accepting, alphabet)
            if actual["accepted"] != (expected == "+"):
                raise MergeConflict(f"Sample classification mismatch: {word!r}, expected {expected}")
            samples.append({"input": word, "expected": expected, **actual})
    return samples


def probe_points(guards):
    boundaries = sorted({0.0} | {bound for guard in guards for bound in guard[:2] if math.isfinite(bound)})
    return boundaries + [(left + right) / 2 for left, right in zip(boundaries, boundaries[1:])] + [boundaries[-1] + 1]


def validate_output(transitions, size, alphabet, raw=None):
    """Check determinism, totality and preservation of every active SMT region.

    Interval endpoints and one point between each pair suffice: both relations
    are constant on each cell of their common interval partition.
    """
    for source in range(size):
        for symbol in alphabet.values():
            group = transitions.get((source, str(symbol)), {})
            original = (raw or {}).get((source, str(symbol)), {})
            guards = [guard for regions in group.values() for guard in regions]
            old_guards = [guard for regions in original.values() for guard in regions]
            for delay in probe_points(guards + old_guards):
                target = target_at(transitions, source, symbol, delay)
                if target is None or target not in range(size):
                    raise MergeConflict(f"Incomplete output at {source}/{symbol}/{delay}")
                if raw is not None:
                    previous = target_at(raw, source, symbol, delay)
                    if previous is not None and target != previous:
                        raise MergeConflict(f"Postprocessing changed SMT transition at {source}/{symbol}/{delay}")


def complete_transitions(raw, size, alphabet, validate=True):
    """Fill only uncovered cells, preserving exact open/closed SMT guards."""
    completed = {}
    for source in range(size):
        for symbol in alphabet.values():
            group = raw.get((source, str(symbol)), {})
            guards = [guard for regions in group.values() for guard in regions]
            boundaries = sorted({0.0} | {bound for guard in guards for bound in guard[:2] if math.isfinite(bound)})
            cells = []
            for index, lower in enumerate(boundaries):
                cells.append(((lower, lower, True, True), lower))
                upper = boundaries[index + 1] if index + 1 < len(boundaries) else math.inf
                cells.append(((lower, upper, False, False), (lower + upper) / 2 if math.isfinite(upper) else lower + 1))
            merged = []
            for guard, delay in cells:
                target = target_at(raw, source, symbol, delay)
                target = 0 if target is None else target
                if merged and merged[-1][0] == target and merged[-1][1][1] == guard[0]:
                    old = merged[-1][1]
                    merged[-1] = (target, (old[0], guard[1], old[2], guard[3]))
                else:
                    merged.append((target, guard))
            completed[source, str(symbol)] = {}
            for target, guard in merged:
                completed[source, str(symbol)].setdefault(target, []).append(guard)
    if validate:
        validate_output(completed, size, alphabet, raw)
    return completed


def serialize_transitions(transitions, alphabet):
    import test_encoding as upstream
    reverse = {str(value): symbol for symbol, value in alphabet.items()}
    return [{"source": source, "symbol": reverse[symbol], "target": target,
             "guard": upstream.format_regions(guards),
             "regions": [{"lower": lo, "upper": None if math.isinf(hi) else hi,
                          "lower_closed": lc, "upper_closed": hc} for lo, hi, lc, hc in guards]}
            for (source, symbol), targets in sorted(transitions.items()) for target, guards in sorted(targets.items())]


def synthesize_drta(drta, positive, negative, node_color_mode="registered", timeout_ms=10000,
                    certify_minimal=False, max_states=None, encoding_mode="auto", graph_search_policy=None,
                    use_graph_lower_bound=False, lower_bound_cap=None, run_verification=True,
                    eliminate_unknown_colors=None):
    import test_encoding as upstream
    from SampleOracle import minimum_samples
    started = time.perf_counter()
    if encoding_mode not in {"auto", "quotient", "prefix", "graph", "edge", "graph_path"}:
        raise ValueError("encoding_mode must be auto, quotient, prefix, graph, edge or graph_path")
    resolved_mode = encoding_mode
    if resolved_mode == "auto":
        merge_mode = getattr(drta, "merge_metadata", {}).get("mode", "original")
        resolved_mode = "prefix" if merge_mode in {"compatible", "unknown"} else "quotient"
    if resolved_mode == "prefix" and run_verification:
        from PrefixEncoding import validate_original_samples
        validate_original_samples(drta, positive, negative)
    if graph_search_policy is not None and resolved_mode != "graph_path":
        raise ValueError("Graph search constraints require encoding_mode='graph_path'")
    if not run_verification and (resolved_mode not in {"graph_path", "prefix", "quotient"} or certify_minimal):
        raise ValueError("Unverified timing mode requires quotient, prefix or graph_path and independent certification disabled")
    if eliminate_unknown_colors is None:
        metadata = getattr(drta, "merge_metadata", {})
        eliminate_unknown_colors = (metadata.get("construction") == "onthefly"
            and (metadata.get("mode") == "compatible" or
                 (metadata.get("mode") == "unknown" and resolved_mode == "graph_path"))
            and resolved_mode in {"prefix", "graph_path"}
            and (resolved_mode == "prefix" or node_color_mode == "registered"))
    if eliminate_unknown_colors and (resolved_mode not in {"graph_path", "prefix"}
            or (resolved_mode == "graph_path" and node_color_mode != "registered")):
        raise ValueError("Unknown-color elimination requires prefix summaries or graph_path registered color sets")
    lower_bound_certificate, search_start = None, 1
    if use_graph_lower_bound:
        if resolved_mode != "graph_path" or node_color_mode != "registered":
            raise ValueError("Checked graph lower bounds require graph_path with registered node colors")
        from GraphLowerBound import compute_graph_lower_bound
        lower_bound_certificate = compute_graph_lower_bound(drta, positive, negative,
            max_size=lower_bound_cap, verify_proof=run_verification, validate_graph=run_verification)
        search_start = lower_bound_certificate["lower_bound"]
    attempts, total_solver_time = [], 0.0
    # Identity coloring always satisfies a consistent deterministic quotient.
    limit = min(max_states, len(drta.nodes)) if max_states is not None else len(drta.nodes)
    for size in range(search_start, limit + 1):
        encoder = Encoding(drta, size, positive_samples=positive,
                           node_color_mode=node_color_mode, timeout_ms=timeout_ms, encoding_mode=resolved_mode,
                           negative_samples=negative)
        encoder.validate_results = run_verification
        encoder.eliminate_unknown_colors = eliminate_unknown_colors
        if graph_search_policy is not None:
            from GraphSearchConstraints import POLICIES
            if graph_search_policy not in POLICIES:
                raise ValueError(f"Unknown graph search policy: {graph_search_policy}")
            encoder.graph_search_policy = graph_search_policy
        attempt_started = time.perf_counter()
        status, model = encoder.generate_clauses()
        duration = time.perf_counter() - attempt_started
        total_solver_time += duration
        attempts.append({"states": size, "status": str(status), "constraints": len(encoder.clauses),
                         "variables": len(encoder.variables), "encoding_and_solving_seconds": duration})
        bool_count = sum(z3.is_bool(var) for var in encoder.variables.values())
        bit_widths = [var.size() for var in encoder.variables.values() if z3.is_bv(var)]
        attempts[-1]["variable_counts"] = {
            "named_variables": len(encoder.variables), "boolean_variables": bool_count,
            "bitvector_variables": len(bit_widths), "bitvector_bits": sum(bit_widths),
            "boolean_bits": bool_count + sum(bit_widths)}
        if resolved_mode in {"edge", "graph_path"}:
            attempts[-1]["graph_refinement"] = encoder.graph_encoding_info
        if status == z3.unknown:
            reason = getattr(encoder, "edge_unknown_reason", None) or encoder.solver.reason_unknown()
            raise RuntimeError(f"Encoding returned unknown: {reason}")
        if status != z3.sat:
            continue
        accepting = [color for color in range(size) if z3.is_true(model.eval(encoder.color_accepting(color), model_completion=True))]
        raw, names = model_transitions(encoder, model)
        optimization_issue = None
        if run_verification:
            validate_samples(raw, accepting, positive, negative, drta.alphabet)
            optimized = upstream.optimize_transitions_new(names)
            try:
                validate_output(optimized, size, drta.alphabet, raw)
                validate_samples(optimized, accepting, positive, negative, drta.alphabet)
            except MergeConflict as error:
                optimization_issue = str(error)
                optimized = complete_transitions(raw, size, drta.alphabet)
        else:
            # Produce complete guards directly; do not rely on a validation
            # failure to choose the established lossless completion routine.
            optimized = complete_transitions(raw, size, drta.alphabet, validate=False)
        omitted_summaries = getattr(encoder, "eliminated_unknown_summary_nodes", ())
        assignments = {node: [color for color in range(size)
                              if z3.is_true(model.eval(encoder.color_node(node, color), model_completion=True))]
                       for node in drta.nodes if node not in omitted_summaries}
        candidate_states = size
        candidate_accepting = list(accepting)
        candidate_transitions = serialize_transitions(optimized, drta.alphabet)
        prefix_assignments, encoding_certificate = {}, None
        if resolved_mode == "prefix":
            prefix_assignments = {prefix: next(color for color in range(size)
                                  if z3.is_true(model.eval(encoder.color_prefix(prefix, color), model_completion=True)))
                                  for prefix in encoder.prefix_tree.labels}
            for node in omitted_summaries:
                assignments[node] = sorted({prefix_assignments[p] for p in drta.prefix_provenance[node]})
            encoding_certificate = {"method": "prefix_encoding", "states": size,
                                    "scope": "original samples with integer-region delays",
                                    "lower_state_checks": [{"states": row["states"], "status": row["status"]}
                                                           for row in attempts[:-1]],
                                    "witness_validated": run_verification}
        if resolved_mode in {"edge", "graph_path"} and node_color_mode == "registered":
            encoding_certificate = {
                "method": "selective_3drta_" + resolved_mode + "_encoding", "states": size,
                "scope": "original samples with integer-region delays under verified observed graph label roles",
                "merge_mode": getattr(drta, "merge_metadata", {}).get("mode"),
                "lower_state_checks": [{"states": row["states"], "status": row["status"]}
                                       for row in attempts[:-1]],
                "witness_validated": run_verification,
                "all_observed_graph_paths_verified": run_verification,
                "uses_original_prefix_variables": False,
                "state_search_start": search_start,
                "excluded_without_z3": list(range(1, search_start)),
                "lower_bound_proof_verified": bool(lower_bound_certificate and lower_bound_certificate["proof_verified"]),
            }
        certificate, minimum_certified = encoding_certificate, run_verification and encoding_certificate is not None
        returned_from = {"prefix": "prefix_encoding", "graph": "graph_encoding",
                         "edge": "selective_graph_edge_encoding",
                         "graph_path": "selective_graph_path_encoding"}.get(resolved_mode, "3drta_encoding")
        graph_certificate = None
        if resolved_mode == "graph":
            graph_certificate = {
                "method": "3drta_graph_encoding", "states": candidate_states,
                "scope": "input 3DRTA under graph color-set constraints",
                "lower_state_checks": [{"states": row["states"], "status": row["status"]}
                                       for row in attempts[:-1]],
                "witness_validated": True,
            }
        independent_certified = None
        if certify_minimal:
            # Includes the candidate size, so a bounded UNSAT search ending at
            # a SAT witness is a self-contained certificate of state minimality.
            certificate = minimum_samples(positive, negative, size, timeout_ms)
            independent_certified = certificate["minimum_certified"]
            minimum_certified = minimum_certified or independent_certified
            if certificate["status"] == "sat":
                witness = certificate["model"]
                if witness["states"] > size:
                    raise AssertionError("Sample oracle contradicted an independently verified candidate")
                if witness["states"] < size:
                    if encoding_certificate is not None:
                        raise AssertionError("Independent sample solver disagrees with exact-encoding minimality")
                    size, accepting = witness["states"], witness["accepting_states"]
                    raw_oracle = {}
                    for edge in witness["transitions"]:
                        key = edge["source"], str(drta.alphabet[edge["symbol"]])
                        raw_oracle.setdefault(key, {}).setdefault(edge["target"], []).append(tuple(edge["region"]))
                    optimized = complete_transitions(raw_oracle, size, drta.alphabet)
                    returned_from = "sample_oracle_fallback"
        if run_verification:
            samples = validate_samples(optimized, accepting, positive, negative, drta.alphabet)
            validate_output(optimized, size, drta.alphabet)
            stats = upstream.verify_drta_correctness(optimized, accepting, positive, negative, drta.alphabet)
            if stats["total_correct"] != stats["total_samples"]:
                raise MergeConflict(f"Upstream verifier disagrees with independent validation: {stats}")
        else:
            samples = []
            stats = {"performed": False, "total_correct": None, "total_samples": len(positive)+len(negative)}
        report = {"merge_metadata": getattr(drta, "merge_metadata", {"mode": "original"}),
                  "intermediate_states": len(drta.nodes), "final_states": size, "candidate_final_states": candidate_states,
                  "initial_state": 0, "accepting_states": accepting, "candidate_accepting_states": candidate_accepting,
                  "candidate_transitions": candidate_transitions,
                  "node_color_mode": node_color_mode, "node_color_assignments": assignments,
                  "encoding_mode": resolved_mode, "requested_encoding_mode": encoding_mode,
                  "graph_encoding_info": getattr(encoder, "graph_encoding_info", None),
                  "prefix_encoding_info": getattr(encoder, "prefix_encoding_info", None),
                  "graph_minimum_certificate": graph_certificate,
                  "edge_color_assignments": None,
                  "prefix_color_assignments": prefix_assignments,
                  "prefix_provenance": getattr(drta, "prefix_provenance", None),
                  "prefix_labels": getattr(getattr(drta, "original_tapta", None), "labels", None),
                  "edge_provenance": getattr(drta, "edge_provenance", None),
                  "attempts": attempts, "verification": stats, "samples": samples,
                  "validation_performed": run_verification,
                  "lower_bound_cap": lower_bound_cap,
                  "postprocessing_strategy": ("checked_optimizer_with_completion_fallback" if run_verification
                                               else "direct_atomic_completion_without_validation"),
                  "state_search_start": search_start,
                  "states_excluded_without_z3": list(range(1, search_start)),
                  "lower_bound_certificate": lower_bound_certificate,
                  "lower_bound_seconds": lower_bound_certificate["total_seconds"] if lower_bound_certificate else 0.0,
                  "initial_acceptance_forced": False, "minimum_certified": minimum_certified,
                  "minimality_scope": ("unverified candidate; no runtime correctness or minimality checks" if not run_verification else
                                       "original samples with integer-region delays" if minimum_certified else
                                       "input 3DRTA under graph color-set constraints" if resolved_mode == "graph" else
                                       "input 3DRTA under selective single-color constraints" if resolved_mode in {"edge", "graph_path"} else
                                       "returned quotient under encoding"),
                  "certificate": certificate, "returned_from": returned_from,
                  "encoding_minimum_certificate": encoding_certificate,
                  "independent_minimum_certified": independent_certified,
                  "postprocessing_fallback": optimization_issue is not None, "postprocessing_issue": optimization_issue,
                  "transitions": serialize_transitions(optimized, drta.alphabet),
                  "total_solver_time": total_solver_time, "total_seconds": time.perf_counter() - started,
                  "successful_sizes": size, "max_sizes_tried": candidate_states}
        # Graph-path synthesis already has a decoded DRTA and verified walks.
        # Its per-edge color report would reconstruct and evaluate derived
        # formulas solely for diagnostics; leave that optional field empty.
        if resolved_mode == "edge":
            from EdgeEncoding import edge_color
            report["edge_color_assignments"] = {
                index: [color for color in range(candidate_states)
                        if z3.is_true(model.eval(edge_color(encoder, index, color), model_completion=True))]
                for index in range(len(encoder.selective_edges))}
        return report, optimized
    raise RuntimeError(f"No encoding solution in state range {search_start}..{limit}")
