"""Cheap completion restrictions justified by observed paths of the C graph."""
import z3


def add_light_support_cuts(encoder, policy, paths, info):
    size = encoder.n_colors
    edges = encoder.selective_edges
    sources = {(a, r): [] for _, _, a, r in edges}
    for path in paths:
        for position, edge in enumerate(path["edges"]):
            _, _, a, r = edges[edge]
            sources[a, r].append(path["edges"][:position])
    chosen = 0
    for (a, r), walks in sources.items():
        if policy == "static_support":
            if any(walk for walk in walks):
                continue
            chosen += 1
            for color in range(1, size):
                encoder.add_hard_constraint(encoder.transition_targets[a, r, color] == 0,
                    f"Graph token {a}/{r} occurs only at the initial position; unused source {color} completes to 0")
        elif policy == "shallow_support":
            if any(len(walk) > 1 for walk in walks):
                continue
            chosen += 1
            for color in range(size):
                visits = []
                for walk in walks:
                    if not walk:
                        visits.append(z3.BoolVal(color == 0))
                    else:
                        _, _, first_a, first_r = edges[walk[0]]
                        visits.append(encoder.transition_targets[first_a, first_r, 0] == color)
                encoder.add_hard_constraint(z3.Or(encoder.transition_targets[a, r, color] == 0, *visits),
                    f"Shallow graph traversal support for nondefault transition {a}/{r}/{color}")
        elif policy == "label_support":
            nodes = [edges[walk[-1]][1] if walk else encoder.min3drta.root for walk in walks]
            label = True if all(v in encoder.min3drta.accepting for v in nodes) else (
                False if all(v in encoder.min3drta.rejecting for v in nodes) else None)
            if label is None:
                continue
            chosen += 1
            for color in range(size):
                source_label = encoder.color_accepting(color)
                encoder.add_hard_constraint(z3.Or(encoder.transition_targets[a, r, color] == 0,
                    source_label if label else z3.Not(source_label)),
                    f"Observed source-label support for graph token {a}/{r}/{color}")
    info["completion_support_kind"] = policy
    info["statically_restricted_tokens"] = chosen
