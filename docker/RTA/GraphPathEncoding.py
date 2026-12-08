"""Constraint-level graph encoding without expression/model/result memoization.

Each actual graph node v carries Boolean colors X[v,c]. Each observed token
and source color has one b-bit target T[a,R,c], bounded by the candidate size.
Y[a,R,c,d] is the expression T[a,R,c] == d, not an independent onehot table.

An observed walk is composed from state 0 along its ACTUAL graph edges. For U,
node colors describe observed labeled visits; unknown visits do not inherit
labels assigned by merging. There are no free
prefix variables, proof predicates, retained-tree reads or sample-oracle calls.

Under the verified C graph contract, all nodes/edges are visited by these
walks. Their nonemptiness and existential edge coverage follow from the walks;
separate assertions are redundant. Unused-color definitions are also omitted.
The bounded targets retain totality on observed tokens. Unobserved time cells
are completed by the established postprocessor, without adding states.
"""
import time

import z3

from GraphEncoding import graph_edges


def generate_graph_path_clauses(encoder):
    from EdgeEncoding import observed_graph_paths
    graph, size = encoder.min3drta, encoder.n_colors
    validate = getattr(encoder, "validate_results", True)
    edges = graph_edges(graph, validate=validate)
    paths = observed_graph_paths(graph, edges, encoder.positive_samples or [], encoder.negative_samples or [],
                                 validate_contract=validate)
    role_sensitive = getattr(graph, "merge_metadata", {}).get("mode") == "unknown"
    from GraphSearchConstraints import POLICIES, maximal_walks, add_graph_search_constraints
    policy = getattr(encoder, "graph_search_policy", "none")
    if policy not in POLICIES:
        raise ValueError(f"Unknown graph search policy: {policy}")
    eliminate_unknown = getattr(encoder, "eliminate_unknown_colors", False)
    if eliminate_unknown and (encoder.node_color_mode != "registered" or policy not in {
            "none", "drop_short", "witness_anchor", "witness_distinct", "witness_anchor+drop_short"}):
        raise ValueError("Unknown-color elimination is restricted to unrestricted registered node sets and witnessed policies")
    unknown_nodes = (set(graph.nodes)-set(graph.accepting)-set(graph.rejecting)) if eliminate_unknown else set()
    encoder.eliminated_unknown_nodes = frozenset(unknown_nodes)
    observed_paths = paths
    if "drop_short" in policy:
        if role_sensitive:
            raise ValueError("Short-path deletion has not been established for U visit roles")
        paths = maximal_walks(paths)
    if role_sensitive and policy not in {"none", "witness_anchor", "witness_distinct"}:
        raise ValueError("U graph paths support only observed-witness search restrictions")
    tokens = sorted({(a, r) for _, _, a, r in edges})
    width = max(1, (size - 1).bit_length())
    encoder.compact_constraint_log = True
    encoder.selective_edges, encoder.selective_paths = edges, paths
    encoder.edge_gate_mode = "derived"
    encoder.transition_targets = {}
    for node in graph.nodes:
        if node in unknown_nodes:
            continue
        for color in range(size):
            encoder.color_node(node, color)
        if encoder.node_color_mode == "onehot":
            encoder.add_hard_constraint(z3.PbEq([(encoder.color_node(node, c), 1) for c in range(size)], 1),
                                        f"Diagnostic graph node {node} has one color")
    for color in range(size):
        encoder.color_accepting(color)
    root_observed_label = (paths[0]["observed_labels"][0] if paths else "?") if role_sensitive else None
    if graph.root not in unknown_nodes and (not role_sensitive or root_observed_label != "?"):
        encoder.add_hard_constraint(encoder.color_node(graph.root, 0), "Initial graph node contains 0")
    encoder.generate_accept_reject_clauses()
    encoder.generate_color_zero_accepting_constraint()
    for symbol, guard in tokens:
        for color in range(size):
            name = f"target_{symbol}_{guard}_{color}"
            target = z3.BitVec(name, width)
            encoder.variables[name] = target
            encoder.transition_targets[symbol, guard, color] = target
            if size < 2**width:
                encoder.add_hard_constraint(z3.ULT(target, size),
                                            f"Graph table target {symbol}/{guard}/{color} is in range")
    omitted_membership, retained_membership, omitted_empty_paths = 0, 0, 0
    promoted_unknown_visits = 0
    for index, path in enumerate(paths):
        state = z3.BitVecVal(0, width)
        requirements = []
        for position, edge in enumerate(path["edges"], 1):
            _, target_node, symbol, guard = edges[edge]
            successor = encoder.transition_targets[symbol, guard, size-1]
            for color in reversed(range(size-1)):
                successor = z3.If(state == color, encoder.transition_targets[symbol, guard, color], successor)
            state = successor
            if role_sensitive and path["observed_labels"][position] == "?":
                omitted_membership += size
                promoted_unknown_visits += target_node in graph.accepting or target_node in graph.rejecting
                continue
            if target_node in unknown_nodes:
                omitted_membership += size
                continue
            # Every composed state is in [0,size): the root is 0 and every
            # selected table target is bounded. Exactly one equality is true,
            # so these implications equal the former OR(state=c AND X[v,c]).
            # Exposing each implication avoids auxiliary conjunction choices
            # and propagates a forbidden node color directly to the walk.
            requirements.extend(
                z3.Implies(state == color, encoder.color_node(target_node, color))
                for color in range(size))
            retained_membership += size
        if requirements or not eliminate_unknown:
            encoder.add_hard_constraint(z3.And(*requirements), f"Deterministic composition of graph walk {index}")
        else:
            omitted_empty_paths += 1
    encoder.graph_encoding_info = {
        "nodes": len(graph.nodes), "edges": len(edges), "symbol_region_pairs": len(tokens),
        "uses_original_prefix_constraints": False, "uses_original_prefix_variables": False,
        "reads_original_provenance": False, "node_color_mode": encoder.node_color_mode,
        "node_color_semantics": ("Colors for observed labeled visits at U graph nodes; unknown visits unrestricted"
                                 if role_sensitive else "Graph-node color sets; onehot is diagnostic only"),
        "semantics": "Bounded deterministic targets and coherent observed walks on the actual C/U graph",
        "observed_visit_labels": role_sensitive,
        "promoted_unknown_visits_without_label_inheritance": promoted_unknown_visits,
        "sample_paths": len(paths), "path_strategy": "deterministic_forward_composition",
        "path_cuts": len(paths), "path_formula_cache_entries": 0,
        "edge_gate_mode": "derived", "solver_backend": "Optimize",
        "additional_path_variables": 0, "custom_memoization": False,
        "transition_representation": "bounded_binary_targets", "target_bit_width": width,
        "graph_membership_encoding": "bounded_state_implications",
        "target_variables": len(tokens)*size, "transition_boolean_bits": len(tokens)*size*width,
        "redundant_constraints_omitted": ["node_nonemptiness", "existential_edge_coverage", "unused_color_definitions"],
        "omission_justification": "Every graph node and edge is traversed by a constrained observed graph walk",
        "refinement_rounds": [], "constraint_log": "Descriptions only; exact formulas retained in solver",
        "unknown_color_elimination": eliminate_unknown,
        "eliminated_unknown_nodes": len(unknown_nodes), "eliminated_unknown_variables": len(unknown_nodes)*size,
        "omitted_unknown_membership_implications": omitted_membership,
        "retained_membership_implications": retained_membership, "omitted_empty_path_assertions": omitted_empty_paths,
    }
    if policy != "none":
        encoder.graph_encoding_info["original_observed_paths"] = len(observed_paths)
        encoder.graph_encoding_info["removed_short_walk_constraints"] = len(observed_paths)-len(paths)
        add_graph_search_constraints(encoder, policy, observed_paths)


def solve_graph_path_clauses(encoder):
    from EdgeEncoding import incoherent_paths
    started = time.perf_counter()
    generate_graph_path_clauses(encoder)
    if encoder.timeout_ms is not None:
        remaining = encoder.timeout_ms - int(1000*(time.perf_counter()-started))
        if remaining <= 0:
            encoder.edge_unknown_reason = "Graph-path constraint construction exceeded its per-state budget"
            return z3.unknown, None
        encoder.solver.set(timeout=remaining)
    before = time.perf_counter()
    status = encoder.solver.check()
    info = encoder.graph_encoding_info
    info["refinement_rounds"].append({"status": str(status), "solver_seconds": time.perf_counter()-before,
                                      "path_cuts_before_check": len(encoder.selective_paths)})
    if status != z3.sat:
        return status, None
    model = encoder.solver.model()
    if not getattr(encoder, "validate_results", True):
        info["graph_path_validation_seconds"] = 0.0
        info["all_observed_graph_paths_verified"] = False
        return status, model
    before = time.perf_counter()
    if incoherent_paths(encoder, model):
        raise AssertionError("Deterministic composition failed an observed graph walk")
    info["graph_path_validation_seconds"] = time.perf_counter()-before
    info["all_observed_graph_paths_verified"] = True
    return status, model
