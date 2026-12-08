"""Exact sample constraints attached to the original prefixes of a 3DRTA.

A merged node is a reporting group, not an equality/acceptance obligation.
Every prefix has one color; all prefixes share a deterministic transition table.
This has exactly the sample-consistent model space of the original prefix tree
under the integer-constant atomic-region convention. No sample oracle is used.
"""
import z3
from Compatibility3RTA import region_of
from tAPTA import Region


def validate_provenance(drta):
    tree = getattr(drta, "original_tapta", None)
    groups = getattr(drta, "prefix_provenance", None)
    edges = getattr(drta, "edge_provenance", None)
    if tree is None or groups is None or edges is None:
        raise ValueError("Prefix encoding requires original-prefix provenance; use a tapta, strict, compatible or unknown builder")
    members = [prefix for prefixes in groups.values() for prefix in prefixes]
    if (set(groups) != set(drta.nodes) or len(members) != len(set(members))
            or set(members) != set(tree.labels) or any(not prefixes for prefixes in groups.values())):
        raise ValueError("Prefix provenance must partition every original prefix into the quotient nodes")
    if tree.root not in groups[drta.root]:
        raise ValueError("Initial prefix must belong to the initial quotient node")
    if set(tree.edges) != set(tree.labels) or any(label not in {"+", "-", "?"} for label in tree.labels.values()):
        raise ValueError("Invalid original prefix labels or edge sources")
    incoming = {prefix: 0 for prefix in tree.labels}
    for outgoing in tree.edges.values():
        for target in outgoing.values():
            if target not in incoming:
                raise ValueError("Original prefix edge has an unknown target")
            incoming[target] += 1
    if any(count != (0 if prefix == tree.root else 1) for prefix, count in incoming.items()):
        raise ValueError("Original provenance must be a rooted prefix tree, not a completed quotient")
    reachable, pending = set(), [tree.root]
    while pending:
        node = pending.pop()
        if node not in reachable:
            reachable.add(node)
            pending.extend(tree.edges[node].values())
    if reachable != set(tree.labels):
        raise ValueError("Original prefix tree must have no unreachable nodes")
    group_of = {prefix: node for node, prefixes in groups.items() for prefix in prefixes}
    expected = {(source, target, symbol, tuple(guard), group_of[source], group_of[target])
                for source, outgoing in tree.edges.items() for (symbol, guard), target in outgoing.items()}
    actual = {(edge["source_prefix"], edge["target_prefix"], edge["symbol"], tuple(edge["region"]),
               edge["source_group"], edge["target_group"]) for edge in edges}
    if actual != expected or len(actual) != len(edges):
        raise ValueError("Edge provenance must preserve every original prefix edge exactly once")
    for _, _, symbol, guard, _, _ in expected:
        probe = guard[0] if guard[0] == guard[1] else (guard[0] + guard[1]) / 2
        if symbol not in drta.alphabet or region_of(probe) != guard:
            raise ValueError("Prefix edges must use nonnegative integer atomic regions and the quotient alphabet")
    return tree, groups, edges


def generate_prefix_clauses(encoder):
    tree, groups, edges = validate_provenance(encoder.min3drta)
    encoder.prefix_tree = tree
    colors = range(encoder.n_colors)
    for prefix, label in tree.labels.items():
        variables = [encoder.color_prefix(prefix, color) for color in colors]
        encoder.add_hard_constraint(z3.PbEq([(var, 1) for var in variables], 1),
                                    f"Original prefix {prefix} has exactly one color")
        for color, var in enumerate(variables):
            if label != "?":
                accepting = encoder.color_accepting(color)
                encoder.add_hard_constraint(z3.Implies(var, accepting if label == "+" else z3.Not(accepting)),
                                            f"Original prefix {prefix} retains label {label}")
    encoder.add_hard_constraint(encoder.color_prefix(tree.root, 0), "Initial original prefix uses color 0")
    encoder.generate_color_zero_accepting_constraint()

    tokens = sorted({(edge["symbol"], tuple(edge["region"])) for edge in edges})
    for symbol, guard in tokens:
        region = str(Region(*guard))
        for source_color in colors:
            outgoing = [encoder.parent_relation(encoder.min3drta.alphabet[symbol], region, source_color, target_color)
                        for target_color in colors]
            encoder.add_hard_constraint(z3.PbEq([(var, 1) for var in outgoing], 1),
                                        f"State {source_color}, {symbol}@{region} has exactly one successor")
    for edge in edges:
        region = str(Region(*edge["region"]))
        for source_color in colors:
            for target_color in colors:
                endpoints = z3.And(encoder.color_prefix(edge["source_prefix"], source_color),
                                   encoder.color_prefix(edge["target_prefix"], target_color))
                transition = encoder.parent_relation(encoder.min3drta.alphabet[edge["symbol"]], region,
                                                     source_color, target_color)
                encoder.add_hard_constraint(z3.Implies(endpoints, transition),
                                            f"Original edge {edge['source_prefix']}->{edge['target_prefix']} retains its transition")

    # These equalities define group summaries; they impose no additional labels
    # or outgoing-edge obligations on the group, even when onehot is requested.
    omitted = (set(groups)-set(encoder.min3drta.accepting)-set(encoder.min3drta.rejecting)
               if getattr(encoder, "eliminate_unknown_colors", False) else set())
    encoder.eliminated_unknown_summary_nodes = frozenset(omitted)
    for node, prefixes in groups.items():
        if node in omitted:
            # This variable occurs only in its definition. Existentially
            # eliminate it; reconstruct its exact summary after solving.
            continue
        for color in colors:
            encoder.add_hard_constraint(encoder.color_node(node, color) == z3.Or(*[
                encoder.color_prefix(prefix, color) for prefix in prefixes]),
                f"Group {node} summarizes original prefixes using color {color}")
    encoder.prefix_encoding_info = {
        "unknown_color_elimination": bool(getattr(encoder, "eliminate_unknown_colors", False)),
        "eliminated_unknown_nodes": len(omitted),
        "eliminated_unknown_variables": len(omitted)*encoder.n_colors,
        "removed_unknown_summary_constraints": len(omitted)*encoder.n_colors,
        "original_prefix_onehot_preserved": True,
        "semantics": "Eliminate only unknown group summaries; retain every original prefix state and edge"}
    for color in colors:
        used = z3.Bool(f"color_{color}_used")
        encoder.variables[str(used)] = used
        encoder.add_hard_constraint(used == z3.Or(*[encoder.color_prefix(prefix, color) for prefix in tree.labels]),
                                    f"Definition of prefix color {color} usage")


def validate_original_samples(drta, positive, negative):
    """The claimed sample scope must match the retained original prefix labels."""
    tree, _, _ = validate_provenance(drta)
    required = {tree.root: "?"}
    for expected, words in [("+", positive), ("-", negative)]:
        for word in words:
            node = tree.root
            for symbol, delay in word:
                node = tree.edges[node].get((symbol, region_of(delay)))
                if node is None:
                    raise ValueError("Original-prefix provenance does not cover the supplied samples")
                required.setdefault(node, "?")
            if required[node] not in {"?", expected}:
                raise ValueError("Opposite labels on the same original region word")
            required[node] = expected
    if required != tree.labels:
        raise ValueError("Original-prefix provenance labels do not match the supplied sample set")
