"""Checked clique lower bounds from actual observed walks on a Compatible graph.

This preprocessing constructs no SMT variables and performs no solver calls.
Certificates contain an observed opposite-label suffix for every clique pair.
The heuristic need not find a maximum clique: every checked clique is sound.
"""
import time

from GraphEncoding import graph_edges
from EdgeEncoding import observed_graph_paths
from GraphSearchConstraints import witnessed_cliques


def _verify_paths(paths, certificate):
    walks = [tuple(walk) for walk in certificate["witness_walks"]]
    lower = certificate["lower_bound"]
    if type(lower) is not int or lower < 1 or lower != len(walks) or len(set(walks)) != lower:
        raise ValueError("Lower bound must equal the number of distinct witnessed walks")
    occurrences = {}
    known_walks = {()}
    for sample, path in enumerate(paths):
        for end in range(len(path["edges"])+1):
            walk, suffix = tuple(path["edges"][:end]), tuple(path["tokens"][end:])
            known_walks.add(walk)
            occurrences.setdefault((walk, suffix, path["label"]), sample)
    if not set(walks) <= known_walks:
        raise ValueError("A clique member is not an actual observed graph walk")
    expected = {(i, j) for i in range(lower) for j in range(i+1, lower)}
    seen = set()
    for proof in certificate["pair_witnesses"]:
        left, right = proof["left"], proof["right"]
        if type(left) is not int or type(right) is not int or (left, right) not in expected or (left, right) in seen:
            raise ValueError("Invalid or duplicate clique pair")
        suffix = tuple(tuple(token) for token in proof["common_observed_suffix"])
        labels = proof["left_label"], proof["right_label"]
        if set(labels) != {"+", "-"}:
            raise ValueError("A conflict requires opposite observed labels")
        for member, label, sample_key in ((left, labels[0], "left_sample"), (right, labels[1], "right_sample")):
            key = walks[member], suffix, label
            if key not in occurrences:
                raise ValueError("The claimed suffix conflict is absent from the observed samples")
            sample = proof[sample_key]
            if type(sample) is not int or not 0 <= sample < len(paths):
                raise ValueError("Invalid observed-sample reference")
            path, end = paths[sample], len(walks[member])
            if (tuple(path["edges"][:end]) != walks[member]
                    or tuple(path["tokens"][end:]) != suffix or path["label"] != label):
                raise ValueError("Sample reference does not substantiate this pair")
        seen.add((left, right))
    if seen != expected:
        raise ValueError("The clique certificate is missing pair witnesses")
    return True


def verify_graph_lower_bound(graph, positive, negative, certificate):
    """Recheck a saved proof against the current graph and raw input samples."""
    paths = observed_graph_paths(graph, graph_edges(graph), positive, negative)
    return _verify_paths(paths, certificate)


def compute_graph_lower_bound(graph, positive, negative, max_size=None, verify_proof=True, validate_graph=True):
    started = time.perf_counter()
    edges = graph_edges(graph, validate=validate_graph)
    paths = observed_graph_paths(graph, edges, positive, negative, validate_contract=validate_graph)
    if max_size is None:
        walks, conflicts, indexed = witnessed_cliques(paths)
    else:
        walks, conflicts, indexed = witnessed_cliques(paths, max_size=max_size)
    positions = {tuple(walk): index for index, walk in enumerate(walks)}
    occurrences = {}
    for sample, path in enumerate(paths):
        for end in range(len(path["edges"])+1):
            occurrences.setdefault((tuple(path["edges"][:end]), tuple(path["tokens"][end:]), path["label"]), sample)
    proofs = []
    for conflict in conflicts:
        left, right = tuple(conflict["left_walk"]), tuple(conflict["right_walk"])
        suffix = tuple(conflict["common_observed_suffix"])
        proofs.append({"left": positions[left], "right": positions[right],
            "common_observed_suffix": suffix,
            "left_label": conflict["left_label"], "right_label": conflict["right_label"],
            "left_sample": occurrences[left, suffix, conflict["left_label"]],
            "right_sample": occurrences[right, suffix, conflict["right_label"]]})
    certificate = {"method": "observed_graph_conflict_clique", "lower_bound": len(walks),
        "witness_walks": walks, "pair_witnesses": proofs, "indexed_graph_walks": indexed,
        "observed_paths": len(paths), "graph_nodes": len(graph.nodes), "graph_edges": len(edges),
        "search": "Degree-based greedy seeds and root seed; optional preprocessing size cap",
        "lower_bound_cap": max_size,
        "scope": "Observed sample paths on the supplied C/U 3DRTA; common integer atomic regions",
        "merge_mode": getattr(graph, "merge_metadata", {}).get("mode"),
        "z3_calls": 0, "uses_original_prefix_variables": False, "reads_original_provenance": False}
    analysis_seconds = time.perf_counter()-started
    checking = time.perf_counter()
    if verify_proof:
        _verify_paths(paths, certificate)
    check_seconds = time.perf_counter()-checking
    certificate.update(proof_verified=verify_proof, graph_contract_verified=validate_graph,
        analysis_seconds=analysis_seconds, proof_check_seconds=check_seconds if verify_proof else 0.0,
        total_seconds=time.perf_counter()-started)
    return certificate
