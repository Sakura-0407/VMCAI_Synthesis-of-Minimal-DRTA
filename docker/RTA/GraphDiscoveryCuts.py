"""Canonical first appearance of colors along actual observed graph walks."""
import z3


def add_discovery_order(encoder, paths, info):
    size = encoder.n_colors
    if size == 1:
        info["discovery_auxiliary_variables"] = 0
        return
    # The additional bit prevents overflow in max+1 at 2**b-1.
    width = max(1, (size-1).bit_length())
    frontier = z3.BitVecVal(0, width)
    count = 0
    for path in paths:
        state = z3.BitVecVal(0, width)
        for edge in path["edges"]:
            _, _, a, r = encoder.selective_edges[edge]
            successor = encoder.transition_targets[a, r, size-1]
            for color in reversed(range(size-1)):
                successor = z3.If(state == color, encoder.transition_targets[a, r, color], successor)
            state = successor
            encoder.add_hard_constraint(z3.ULE(z3.ZeroExt(1, state), z3.ZeroExt(1, frontier)+1),
                f"Graph traversal {count} introduces at most the next state number")
            name = f"graph_discovery_max_{count}"
            after = z3.BitVec(name, width)
            encoder.variables[name] = after
            encoder.add_hard_constraint(after == z3.If(z3.UGT(state, frontier), state, frontier),
                f"Maximum color introduced after graph traversal {count}")
            frontier = after
            count += 1
    info.update(discovery_auxiliary_variables=count,
        discovery_semantics="Maximum introduced state number, not a free prefix or graph-walk state variable")
