"""Explicit conflict cuts witnessed by common observed nonempty suffixes."""
from itertools import product


def add_witness_pair_cuts(encoder, paths, info):
    from GraphSearchConstraints import walk_state
    groups = {}
    for path in paths:
        for position in range(len(path["edges"])):
            suffix = tuple(path["tokens"][position:])
            sources = groups.setdefault(suffix, {"+": set(), "-": set()})
            sources[path["label"]].add(path["edges"][:position])
    # Empty suffix endpoint conflicts are already mediated directly by graph
    # labels; omitting that group avoids a quadratic positive x negative set.
    pairs = {tuple(sorted((left, right))) for group in groups.values()
             for left, right in product(group["+"], group["-"])}
    for left, right in sorted(pairs):
        encoder.add_hard_constraint(walk_state(encoder, left) != walk_state(encoder, right),
            f"Observed graph walks {left}/{right} have a common opposite-label suffix")
    info["nonempty_suffix_conflict_pairs"] = len(pairs)
