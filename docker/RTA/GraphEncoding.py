"""Encode an atomic-region 3DRTA directly, without original-prefix variables.

Each graph node carries a nonempty set of output colors. In registered mode,
only registered/merged nodes may carry multiple colors, as in the original
encoder. Every graph label constrains all its node's colors, and every graph
edge constrains the successor of every source color. This preserves the input
3DRTA's defined behavior, including extra behavior introduced by greedy merges;
it does not claim the unrestricted minimum for the original sample set.
"""
import math

import z3
from tAPTA import Region


def atomic_guard(text):
    """Return a canonical point/open unit interval from the common partition."""
    text = str(text).replace(" ", "")
    if len(text) < 5 or text[0] not in "[(" or text[-1] not in ")]":
        raise ValueError(f"Graph encoding requires an integer atomic region: {text!r}")
    try:
        lower, upper = map(float, text[1:-1].split(","))
    except ValueError as error:
        raise ValueError(f"Invalid graph region: {text!r}") from error
    if not (math.isfinite(lower) and math.isfinite(upper)
            and lower >= 0 and lower.is_integer() and upper.is_integer()):
        raise ValueError(f"Graph encoding requires a finite integer atomic region: {text!r}")
    closed_lower, closed_upper = text[0] == "[", text[-1] == "]"
    point = lower == upper and closed_lower and closed_upper
    gap = upper == lower + 1 and not closed_lower and not closed_upper
    if not (point or gap):
        raise ValueError(f"Refine graph guards to integer atomic regions first: {text!r}")
    return str(Region(int(lower), int(upper), closed_lower, closed_upper))


def graph_edges(drta, validate=True):
    """Validate and deduplicate the actual graph, never reading provenance."""
    if not validate:
        return sorted({(source, target, symbol, atomic_guard(guard))
                       for (source, target, _), (symbol, guard) in drta.edge_labels.items()})
    nodes, symbols = set(drta.nodes), set(drta.alphabet.values())
    if drta.root not in nodes:
        raise ValueError("The initial graph node is missing")
    if not (set(drta.accepting) | set(drta.rejecting)) <= nodes:
        raise ValueError("A graph label references an unknown node")
    buckets, edges = {}, set()
    for (source, target, _), (symbol, guard) in drta.edge_labels.items():
        if source not in nodes or target not in nodes or symbol not in symbols:
            raise ValueError("A graph edge references an unknown node or symbol")
        guard = atomic_guard(guard)
        key = source, symbol, guard
        if key in buckets and buckets[key] != target:
            raise ValueError(f"Nondeterministic input graph at {key!r}")
        buckets[key] = target
        edges.add((source, target, symbol, guard))
    return sorted(edges)


def generate_graph_clauses(encoder):
    """Build label, deterministic-table and edge-preservation constraints."""
    drta = encoder.min3drta
    edges = graph_edges(drta)
    colors = range(encoder.n_colors)
    tokens = sorted({(symbol, guard) for _, _, symbol, guard in edges})

    encoder.generate_onehot_color_clauses()
    encoder.generate_accept_reject_clauses()
    encoder.generate_color_zero_accepting_constraint()

    # Atomic guards are pairwise disjoint. Exactly one target per cell gives a
    # deterministic table, including cells not used by a particular graph node.
    for symbol, guard in tokens:
        for source_color in colors:
            successors = [encoder.parent_relation(symbol, guard, source_color, target_color)
                          for target_color in colors]
            encoder.add_hard_constraint(
                z3.PbEq([(variable, 1) for variable in successors], 1),
                f"Graph table {source_color}/{symbol}/{guard} has exactly one successor")

    # A source node represents a color set. Every member's successor must belong
    # to the target set; a selected source color cannot ignore an outgoing edge.
    for source, target, symbol, guard in edges:
        for source_color in colors:
            for target_color in colors:
                encoder.add_hard_constraint(
                    z3.Implies(
                        z3.And(encoder.color_node(source, source_color),
                               encoder.parent_relation(symbol, guard, source_color, target_color)),
                        encoder.color_node(target, target_color)),
                    f"3DRTA edge {source}->{target} via {symbol}/{guard} preserves color successors")

    encoder.generate_min_colors_used_clauses()
    encoder.graph_encoding_info = {
        "nodes": len(drta.nodes), "edges": len(edges), "symbol_region_pairs": len(tokens),
        "uses_original_prefix_constraints": False,
        "node_color_mode": encoder.node_color_mode,
        "semantics": "Each 3DRTA label and edge constrains every color of its source node",
    }
