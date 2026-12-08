"""Selective graph-edge encoding for label-preserving OTF compatible merges.

X[v,c] is a color in a graph node, H[e,c] enables a graph edge for that
color, and Y[a,R,c,d] is the shared deterministic transition table. Graph
edges constrain only enabled colors, not every color in the source node.

Local edge coverage alone loses correlations between successive edges. We
therefore refine with whole observed paths in this very graph. A path formula
composes H and Y relations; it introduces no original-prefix color variables,
reads no retained prefix tree, and never invokes an independent sample solver.

The graph_path variant uses bounded binary transition targets and forward
composition on actual graph walks (GraphPathEncoding.py). It has no custom
formula, model or result memoization, or independent prefix color variables.

Exactness for verified C graphs: given any sample-consistent k-state DRTA,
place in X[v] the states reached by observed prefixes visiting v, and in H[e]
the source states of observed traversals of e. This satisfies every local
constraint and every observed path. Conversely, an accepted model realizes
all observed paths through their correctly labeled graph endpoints. Thus
UNSAT at lower k followed by a validated model certifies the sample minimum
within the common integer-region partition. Unknown merges do not satisfy
the label-preserving contract and are excluded.
"""
import time

import z3

from Compatibility3RTA import region_of
from GraphEncoding import graph_edges
from tAPTA import Region


def edge_color(encoder, edge, color):
    if getattr(encoder, "edge_gate_mode", "explicit") == "derived":
        source, target, symbol, guard = encoder.selective_edges[edge]
        return z3.And(encoder.color_node(source, color), z3.Or(*[
            z3.And(encoder.parent_relation(symbol, guard, color, dest),
                   encoder.color_node(target, dest)) for dest in range(encoder.n_colors)]))
    name = f"edge_{edge}_color_{color}"
    if name not in encoder.variables:
        encoder.variables[name] = z3.Bool(name)
    return encoder.variables[name]


def observed_graph_paths(drta, edges, positive, negative, validate_contract=True):
    """Walk samples on the actual C/U graph with their observed label roles.

    No original tree or membership/provenance information is consulted. In
    C preserves every prefix label. U may promote an unknown prefix, so its
    paths additionally carry observed labels, including unknown visits.
    """
    mode = getattr(drta, "merge_metadata", {}).get("mode")
    if mode not in {"compatible", "unknown"}:
        raise ValueError("Observed graph paths require Compatible (C) or Unknown (U) construction")
    labeled_words = {}
    for expected, samples in (("+", positive), ("-", negative)):
        for word in samples:
            tokens = tuple((drta.alphabet[symbol], str(Region(*region_of(delay))))
                           for symbol, delay in word)
            if tokens in labeled_words and labeled_words[tokens] != expected:
                raise ValueError("Conflicting labels on the same regional word")
            labeled_words[tokens] = expected
    outgoing = {(source, symbol, guard): (index, target)
                for index, (source, target, symbol, guard) in enumerate(edges)}
    if not validate_contract:
        paths = []
        for tokens, expected in sorted(labeled_words.items()):
            node, path = drta.root, []
            for symbol, guard in tokens:
                index, node = outgoing[node, symbol, guard]
                path.append(index)
            record = {"edges": tuple(path), "label": expected, "tokens": tokens}
            if mode == "unknown":
                record["observed_labels"] = tuple(labeled_words.get(tokens[:end], "?")
                                                   for end in range(len(tokens)+1))
            paths.append(record)
        return paths
    labels = {node: "+" if node in drta.accepting else "-" if node in drta.rejecting else "?"
              for node in drta.nodes}
    paths, visited_nodes, visited_edges = [], {drta.root}, set()
    for tokens, expected in sorted(labeled_words.items()):
        node, path, observed_labels = drta.root, [], []
        for position in range(len(tokens) + 1):
            expected_here = labeled_words.get(tokens[:position], "?")
            observed_labels.append(expected_here)
            if labels[node] != expected_here and (mode == "compatible" or expected_here != "?"):
                raise ValueError(f"The graph does not preserve C labels on observed prefixes: "
                                 f"node {node}, expected {expected_here}, found {labels[node]}")
            if position == len(tokens):
                break
            symbol, guard = tokens[position]
            if (node, symbol, guard) not in outgoing:
                raise ValueError("An observed sample path is missing from the 3DRTA")
            index, node = outgoing[node, symbol, guard]
            path.append(index)
            visited_edges.add(index)
            visited_nodes.add(node)
        record = {"edges": tuple(path), "label": expected, "tokens": tokens}
        if mode == "unknown":
            record["observed_labels"] = tuple(observed_labels)
        paths.append(record)
    if visited_nodes != set(drta.nodes) or visited_edges != set(range(len(edges))):
        raise ValueError("The C graph must consist of nodes and edges visited by the supplied samples")
    return paths


def generate_edge_clauses(encoder):
    """Build local graph constraints, intentionally weaker than path semantics."""
    if getattr(encoder.min3drta, "merge_metadata", {}).get("mode") != "compatible":
        raise ValueError("Selective edge encoding currently requires Compatible (C) construction; use graph_path for U")
    encoder.compact_constraint_log = True
    encoder.edge_gate_mode = "derived" if encoder.encoding_mode == "graph_path" else "explicit"
    drta, colors = encoder.min3drta, range(encoder.n_colors)
    edges = graph_edges(drta)
    paths = observed_graph_paths(drta, edges, encoder.positive_samples or [],
                                 encoder.negative_samples or [])
    tokens = sorted({(symbol, guard) for _, _, symbol, guard in edges})
    encoder.selective_edges, encoder.selective_paths = edges, paths
    for node in drta.nodes:
        encoder.add_hard_constraint(z3.Or(*[encoder.color_node(node, color) for color in colors]),
                                    f"Graph node {node} has a nonempty color set")
        if encoder.node_color_mode == "onehot":
            encoder.add_hard_constraint(z3.PbEq([(encoder.color_node(node, color), 1)
                                                 for color in colors], 1),
                                        f"Diagnostic single color at graph node {node}")
    # Registered mode here allows color sets at every graph node. It does not
    # rely on retained original-prefix counts to decide which nodes may split.
    encoder.add_hard_constraint(encoder.color_node(drta.root, 0), "Initial graph node contains color 0")
    encoder.generate_accept_reject_clauses()
    encoder.generate_color_zero_accepting_constraint()
    for symbol, guard in tokens:
        for source in colors:
            encoder.add_hard_constraint(z3.PbEq([
                (encoder.parent_relation(symbol, guard, source, target), 1) for target in colors], 1),
                f"Graph transition table {source}/{symbol}/{guard} has exactly one target")
    for index, (source, target, symbol, guard) in enumerate(edges):
        encoder.add_hard_constraint(z3.Or(*[edge_color(encoder, index, color) for color in colors]),
                                    f"Graph edge {index} is enabled for at least one color")
        if encoder.edge_gate_mode == "derived":
            # Existentially eliminate H: enable every compatible edge/color
            # pair. Enlarging an enabled set never hurts any path obligation.
            continue
        for color in colors:
            enabled = edge_color(encoder, index, color)
            encoder.add_hard_constraint(z3.Implies(enabled, encoder.color_node(source, color)),
                                        f"Enabled edge {index} starts in its source color set")
            # A single implication per source color, instead of k implications
            # per possible target. Y is onehot, so the two forms are equivalent.
            encoder.add_hard_constraint(z3.Implies(enabled, z3.Or(*[
                z3.And(encoder.parent_relation(symbol, guard, color, dest),
                       encoder.color_node(target, dest)) for dest in colors])),
                f"Enabled edge {index} ends in its target color set")
    encoder.generate_min_colors_used_clauses()
    encoder.graph_encoding_info = {
        "nodes": len(drta.nodes), "edges": len(edges), "symbol_region_pairs": len(tokens),
        "uses_original_prefix_constraints": False, "uses_original_prefix_variables": False,
        "reads_original_provenance": False, "node_color_mode": encoder.node_color_mode,
        "node_color_semantics": "All nodes may carry color sets; onehot is diagnostic only",
        "semantics": "Edge-specific enabled colors with coherent observed graph path refinement",
        "sample_paths": len(paths), "refinement_rounds": [], "path_cuts": 0,
        "path_formula_cache_entries": 0,
        "edge_gate_mode": encoder.edge_gate_mode,
        "path_strategy": ("local_precheck_then_all_paths" if encoder.encoding_mode == "graph_path"
                          else "lazy_incoherent_paths"),
        "solver_backend": "Optimize",
        "additional_path_variables": 0,
        "constraint_log": "Descriptions only; exact formulas retained in solver and hard_constraints",
    }


def graph_path_formula(encoder, path, cache):
    """Backward graph-path composition with shared suffix expressions.

    OTF merges completed suffixes, so reuse the same suffix obligations rather
    than create a color variable at every original prefix. The last edge only
    needs its enabled-color bit: local graph constraints already guarantee its
    target membership and label under the deterministic table.
    """
    size = encoder.n_colors
    if encoder.encoding_mode == "graph_path":
        # Deliberately rebuild the formula for each graph walk: no expression
        # memoization in the constraint-only experiment.
        after = tuple(z3.BoolVal(True) for _ in range(size))
        for position, index in enumerate(reversed(path["edges"])):
            source, _, symbol, guard = encoder.selective_edges[index]
            after = (tuple(edge_color(encoder, index, c) for c in range(size)) if position == 0 else
                     tuple(z3.And(encoder.color_node(source, c), z3.Or(*[
                         z3.And(encoder.parent_relation(symbol, guard, c, d), after[d])
                         for d in range(size)])) for c in range(size)))
        return after[0]
    cache.setdefault((), tuple(z3.BoolVal(True) for _ in range(size)))
    key = ()
    for index in reversed(path["edges"]):
        previous = key
        key = (index,) + key
        if key in cache:
            continue
        source_node, _, symbol, guard = encoder.selective_edges[index]
        if not previous:
            cache[key] = tuple(edge_color(encoder, index, color) for color in range(size))
        else:
            after = cache[previous]
            # For a derived gate, after[d] already implies membership in this
            # edge's target node. Thus OR(Y[c,d] & after[d]) implies the target
            # part of A[e,c]; only the source membership remains to be added.
            # Explicit H gates still have to be checked independently.
            cache[key] = tuple(z3.And(
                encoder.color_node(source_node, source)
                if encoder.edge_gate_mode == "derived" else edge_color(encoder, index, source), z3.Or(*[
                z3.And(encoder.parent_relation(symbol, guard, source, target), after[target])
                for target in range(size)])) for source in range(size))
    return cache[key][0]


def incoherent_paths(encoder, model):
    """Check every actual run against graph nodes, enabled edges and labels."""
    size = encoder.n_colors
    bad = []
    for index, path in enumerate(encoder.selective_paths):
        color, coherent = 0, True
        roles = path.get("observed_labels")
        for position, edge in enumerate(path["edges"]):
            source, target, symbol, guard = encoder.selective_edges[edge]
            if (roles is None or roles[position] != "?") and not z3.is_true(model.eval(
                    encoder.color_node(source, color), model_completion=True)):
                coherent = False
            if encoder.edge_gate_mode != "derived" and not z3.is_true(model.eval(
                    edge_color(encoder, edge, color), model_completion=True)):
                coherent = False
            color = next(dest for dest in range(size) if z3.is_true(model.eval(
                encoder.parent_relation(symbol, guard, color, dest), model_completion=True)))
            if (roles is None or roles[position+1] != "?") and not z3.is_true(model.eval(
                    encoder.color_node(target, color), model_completion=True)):
                coherent = False
        correct = z3.is_true(model.eval(encoder.color_accepting(color), model_completion=True)) == (path["label"] == "+")
        if not (coherent and correct):
            bad.append(index)
    return bad


def solve_edge_clauses(encoder):
    if encoder.encoding_mode == "graph_path":
        from GraphPathEncoding import solve_graph_path_clauses
        return solve_graph_path_clauses(encoder)
    generate_edge_clauses(encoder)
    info, cuts, cache = encoder.graph_encoding_info, set(), {}
    started = time.perf_counter()
    while True:
        if encoder.timeout_ms is not None:
            remaining = encoder.timeout_ms - int(1000 * (time.perf_counter() - started))
            if remaining <= 0:
                encoder.edge_unknown_reason = "Selective graph refinement exceeded its per-state time budget"
                return z3.unknown, None
            encoder.solver.set(timeout=remaining)
        before = time.perf_counter()
        status = encoder.solver.check()
        row = {"status": str(status), "solver_seconds": time.perf_counter() - before,
               "path_cuts_before_check": len(cuts)}
        info["refinement_rounds"].append(row)
        if status != z3.sat:
            return status, None
        model = encoder.solver.model()
        bad = incoherent_paths(encoder, model)
        row["incoherent_paths"] = len(bad)
        if not bad:
            info["all_observed_graph_paths_verified"] = True
            return status, model
        if any(index in cuts for index in bad):
            raise AssertionError("A graph path already constrained by a cut is still incoherent")
        for index in bad:
            encoder.add_hard_constraint(graph_path_formula(encoder, encoder.selective_paths[index], cache),
                                        f"Coherent observed walk {index} through 3DRTA edges")
            cuts.add(index)
        info["path_cuts"] = len(cuts)
        info["path_formula_cache_entries"] = len(cache)
