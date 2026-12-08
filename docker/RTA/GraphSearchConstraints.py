"""Search restrictions and witnessed consequences on actual observed C walks.

No retained prefix tree, independent prefix variables, answer cache or oracle
is used. Graph-walk indices below describe a finite incompatibility graph;
they never store reusable Z3 formulas or evaluated solver results.
"""
import z3


POLICIES = {"none", "incoming", "different_rows", "unknown_full", "witness_distinct",
            "witness_anchor", "drop_short", "witness_anchor+drop_short",
            "transition_support", "self_support", "node_support", "node_support+transition_support",
            "transition_support+drop_short", "witness_anchor+transition_support",
            "witness_anchor+transition_support+drop_short", "static_support", "shallow_support", "label_support",
            "static_support+unknown_full", "shallow_support+unknown_full", "witness_anchor+unknown_full",
            "witness_anchor+unknown_full+drop_short", "unknown_full+drop_short", "witness_pairs",
            "witness_anchor+witness_pairs", "witness_pairs+drop_short", "discovery_order", "discovery_order+drop_short"}


def maximal_walks(paths):
    """A shorter full constraint is included in any extending observed walk."""
    proper = {path["edges"][:end] for path in paths for end in range(len(path["edges"]))}
    return [path for path in paths if path["edges"] not in proper]


def walk_state(encoder, walk):
    size = encoder.n_colors
    width = max(1, (size-1).bit_length())
    state = z3.BitVecVal(0, width)
    for edge in walk:
        _, _, symbol, guard = encoder.selective_edges[edge]
        after = encoder.transition_targets[symbol, guard, size-1]
        for color in reversed(range(size-1)):
            after = z3.If(state == color, encoder.transition_targets[symbol, guard, color], after)
        state = after
    return state


def witnessed_cliques(paths, max_size=None):
    """Find cliques using ONLY suffixes that occur after each actual walk.

    In particular, walking an arbitrary merged-graph suffix is insufficient:
    it can invent the very universal-inheritance condition that loses minima.
    """
    if max_size is not None and (type(max_size) is not int or max_size < 1):
        raise ValueError("Clique size cap must be a positive integer")
    walks = sorted({path["edges"][:end] for path in paths
                    for end in range(len(path["edges"])+1)}, key=lambda w: (len(w), w))
    if not walks:
        walks = [()]
    ids = {walk: index for index, walk in enumerate(walks)}
    futures, obligations = {}, [dict() for _ in walks]
    for path in paths:
        for end in range(len(path["edges"])+1):
            vertex = ids[path["edges"][:end]]
            suffix = tuple(path["tokens"][end:])
            label = path["label"]
            group = futures.setdefault(suffix, {"+": 0, "-": 0})
            group[label] |= 1 << vertex
            obligations[vertex][suffix] = label
    adjacent = [0]*len(walks)
    for group in futures.values():
        for label, opposite in (("+", "-"), ("-", "+")):
            bits = group[label]
            while bits:
                bit = bits & -bits
                vertex = bit.bit_length()-1
                adjacent[vertex] |= group[opposite]
                bits ^= bit
    assert all(not neighbors & (1 << vertex) for vertex, neighbors in enumerate(adjacent))

    def greedy(seed):
        chosen, candidates = [seed], adjacent[seed]
        while candidates and (max_size is None or len(chosen) < max_size):
            vertices = []
            bits = candidates
            while bits:
                bit = bits & -bits
                vertices.append(bit.bit_length()-1)
                bits ^= bit
            vertex = max(vertices, key=lambda v: ((adjacent[v] & candidates).bit_count(), -v))
            chosen.append(vertex)
            candidates &= adjacent[vertex]
        return chosen

    seeds = sorted(range(len(walks)), key=lambda v: (-adjacent[v].bit_count(), v))[:12]
    cliques = []
    for seed in seeds:
        cliques.append(greedy(seed))
        if max_size is not None and len(cliques[-1]) >= max_size:
            break
    root = ids[()]
    cliques.append(greedy(root))
    chosen = max(cliques, key=lambda c: (len(c), -sum(len(walks[v]) for v in c)))
    chosen = sorted(chosen, key=lambda v: (len(walks[v]), walks[v]))
    proofs = []
    for index, left in enumerate(chosen):
        for right in chosen[index+1:]:
            suffix = next(suffix for suffix, label in obligations[left].items()
                          if suffix in obligations[right] and obligations[right][suffix] != label)
            proofs.append({"left_walk": walks[left], "right_walk": walks[right],
                           "common_observed_suffix": suffix,
                           "left_label": obligations[left][suffix], "right_label": obligations[right][suffix]})
    return [walks[v] for v in chosen], proofs, len(walks)


def add_graph_search_constraints(encoder, policy, observed_paths):
    if policy not in POLICIES:
        raise ValueError(f"Unknown graph search policy: {policy}")
    if "unknown_full" in policy and encoder.node_color_mode != "registered":
        raise ValueError("Full unknown color sets require registered graph-node color semantics")
    before = len(encoder.clauses)
    size, graph = encoder.n_colors, encoder.min3drta
    info = {"policy": policy, "original_prefix_variables": False, "custom_memoization": False}
    if policy == "incoming":
        tokens = sorted({(a, r) for _, _, a, r in encoder.selective_edges})
        # At a sample minimum every state is observed-reachable. Numbering
        # reachable states by first discovery gives an earlier parent.
        for target in range(1, size):
            encoder.add_hard_constraint(z3.Or(*[
                encoder.transition_targets[a, r, source] == target
                for source in range(target) for a, r in tokens]),
                f"Reachable canonical state {target} has an earlier incoming parent")
    elif policy == "different_rows":
        tokens = sorted({(a, r) for _, _, a, r in encoder.selective_edges})
        # Identical acceptance and target rows could be merged without losing
        # any observed behavior; therefore they cannot occur in a minimum.
        for left in range(size):
            for right in range(left+1, size):
                encoder.add_hard_constraint(z3.Or(
                    encoder.color_accepting(left) != encoder.color_accepting(right),
                    *[encoder.transition_targets[a, r, left] != encoder.transition_targets[a, r, right]
                      for a, r in tokens]), f"Minimum states {left}/{right} cannot have identical rows")
    elif policy == "unknown_full":
        for node in graph.nodes:
            if node not in graph.accepting and node not in graph.rejecting:
                for color in range(size):
                    encoder.add_hard_constraint(encoder.color_node(node, color),
                        f"Canonical unrestricted colors of unknown graph node {node}/{color}")
    elif policy.startswith(("witness_anchor", "witness_distinct")):
        walks, proofs, contexts = witnessed_cliques(observed_paths)
        # These are computed expressions of the existing table, NOT free
        # state-assignment variables for the walk prefixes.
        states = [walk_state(encoder, walk) for walk in walks]
        encoder.add_hard_constraint(z3.Distinct(*states) if len(states) > 1 else z3.BoolVal(True),
                                    "Observed opposite-suffix witnesses require distinct states")
        if policy.startswith("witness_anchor") and len(walks) <= size:
            # Keep state 0 fixed. In clique order, number the NONZERO anchor
            # states 1,2,... . Which anchor (if any) equals the initial state
            # remains free. Thus every automaton has a permitted renaming.
            for index, state in enumerate(states):
                earlier_zero = z3.Or(*[previous == 0 for previous in states[:index]])
                choices = [state == 0]
                if index > 0:
                    choices.append(z3.And(earlier_zero, state == index))
                if index+1 < size:
                    choices.append(z3.And(z3.Not(earlier_zero), state == index+1))
                encoder.add_hard_constraint(z3.Or(*choices), f"Canonical noninitial witness state {index}")
        info.update(witness_clique_size=len(walks), indexed_graph_walks=contexts,
                    witness_walks=walks, distinctness_proofs=proofs)
    if "witness_pairs" in policy:
        from GraphWitnessPairs import add_witness_pair_cuts
        add_witness_pair_cuts(encoder, observed_paths, info)
    if "discovery_order" in policy:
        from GraphDiscoveryCuts import add_discovery_order
        add_discovery_order(encoder, observed_paths, info)
        encoder.graph_encoding_info["additional_discovery_variables"] = info["discovery_auxiliary_variables"]
    if "unknown_full" in policy and policy != "unknown_full":
        for node in graph.nodes:
            if node not in graph.accepting and node not in graph.rejecting:
                for color in range(size):
                    encoder.add_hard_constraint(encoder.color_node(node, color),
                        f"Canonical unrestricted colors of unknown graph node {node}/{color}")
    light = next((kind for kind in ("static_support", "shallow_support", "label_support")
                  if kind in policy.split("+")), None)
    if light:
        from GraphSupportCuts import add_light_support_cuts
        add_light_support_cuts(encoder, light, observed_paths, info)
    if any(kind in policy.split("+") for kind in ("transition_support", "self_support", "node_support")):
        # These occurrence lists INDEX the new support relation. They are not
        # a memo of formulas, prefixes or solver evaluations: each observed
        # graph walk is composed afresh, without cross-walk term lookup.
        width = max(1, (size-1).bit_length())
        node_visits = {node: [] for node in graph.nodes}
        node_visits[graph.root].append(z3.BitVecVal(0, width))
        edge_visits = {(a, r): [] for _, _, a, r in encoder.selective_edges}
        for path in observed_paths:
            state = z3.BitVecVal(0, width)
            for edge in path["edges"]:
                _, target, symbol, guard = encoder.selective_edges[edge]
                edge_visits[symbol, guard].append(state)
                after = encoder.transition_targets[symbol, guard, size-1]
                for color in reversed(range(size-1)):
                    after = z3.If(state == color, encoder.transition_targets[symbol, guard, color], after)
                state = after
                node_visits[target].append(state)
        if "transition_support" in policy or policy == "self_support":
            for (symbol, guard), sources in edge_visits.items():
                for color in range(size):
                    default = color if policy == "self_support" else 0
                    encoder.add_hard_constraint(z3.Or(
                        encoder.transition_targets[symbol, guard, color] == default,
                        *[source == color for source in sources]),
                        f"Nondefault graph transition {symbol}/{guard}/{color} needs an observed traversal")
            info.update(canonical_unobserved_target="self" if policy == "self_support" else 0,
                        transition_support_constraints=len(edge_visits)*size)
        if "node_support" in policy:
            for node, reached in node_visits.items():
                for color in range(size):
                    encoder.add_hard_constraint(z3.Implies(encoder.color_node(node, color),
                        z3.Or(*[state == color for state in reached])),
                        f"Graph color {node}/{color} needs an observed visit")
            info["node_support_constraints"] = len(node_visits)*size
        info["observed_graph_traversals"] = sum(len(sources) for sources in edge_visits.values())
    info["added_constraints"] = len(encoder.clauses)-before
    encoder.graph_encoding_info["search_constraints"] = info
