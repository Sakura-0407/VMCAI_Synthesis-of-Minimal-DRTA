"""Regional, sorted incremental construction with transactional compatibility merges.

Only completed suffixes enter the register. The current word's unfinished path
is never merged, so subsequent samples cannot relabel a shared representative.
Original prefixes remain separate for the exact prefix SMT encoding. This is a
greedy construction: neither the quotient size nor its shape is canonical.
"""
from collections import defaultdict, deque
import time

from Compatibility3RTA import Automaton, MergeConflict, join_labels, region_of


class OnTheFlyBuilder:
    def __init__(self, mode="compatible"):
        if mode not in {"compatible", "unknown"}:
            raise ValueError("On-the-fly mode must be compatible or unknown")
        self.mode = mode
        self.original = Automaton({}, {}, {}, 0)
        self.parent, self.labels, self.edges, self.members = {}, {}, {}, {}
        self.closed, self.registered_labels = set(), {}
        self.register = defaultdict(set)
        self.history = []
        self.stats = {
            "merge_attempts": 0, "accepted_attempts": 0, "rejected_attempts": 0,
            "label_filtered_candidates": 0, "committed_unions": 0,
            "recursive_unions_attempted": 0, "outgoing_entries_scanned": 0,
            "successful_merge_seconds": 0.0, "rejected_merge_seconds": 0.0,
            "peak_live_states": 0, "rejected_examples": [],
        }
        self.new_state()

    def new_state(self):
        state = len(self.parent)
        self.parent[state] = state
        self.labels[state], self.edges[state], self.members[state] = "?", {}, {state}
        self.original.labels[state], self.original.edges[state] = "?", {}
        self.original.members[state] = {state}
        self.stats["peak_live_states"] = max(self.stats["peak_live_states"], len(self.labels))
        return state

    def find(self, state):
        # No path compression here: every speculative parent update must be
        # reversible, including lookups made while resolving successor pairs.
        while self.parent[state] != state:
            state = self.parent[state]
        return state

    def _refresh_register(self, touched):
        for state in touched:
            previous = self.registered_labels.pop(state, None)
            if previous is not None:
                self.register[previous].discard(state)
        for state in {self.find(state) for state in touched}:
            if state in self.closed:
                self.register[self.labels[state]].add(state)
                self.registered_labels[state] = self.labels[state]

    def try_merge(self, left, right):
        """Commit a deterministic quotient, or undo every speculative change.

        Only the outgoing maps of affected representatives are copied. Incoming
        edges retain alias IDs and resolve them through find(), avoiding scans
        of the entire graph after every union.
        """
        left, right = self.find(left), self.find(right)
        if left == right:
            return True
        if left not in self.closed or right not in self.closed:
            raise ValueError("Unfinished prefixes cannot be merged")
        started = time.perf_counter()
        self.stats["merge_attempts"] += 1
        journal, removed, touched = [], [], set()
        pending = deque([(left, right)])
        try:
            while pending:
                p, q = self.find(pending[0][0]), self.find(pending[0][1])
                pending.popleft()
                if p == q:
                    continue
                if p not in self.closed or q not in self.closed:
                    raise ValueError("Completed subgraphs must be closed under transitions")
                self.stats["recursive_unions_attempted"] += 1
                label = join_labels(self.labels[p], self.labels[q], self.mode)
                keep, remove = min(p, q), max(p, q)
                journal.append((keep, remove, self.labels[keep], self.edges[keep]))
                outgoing = dict(self.edges[keep])
                self.stats["outgoing_entries_scanned"] += len(outgoing) + len(self.edges[remove])
                self.parent[remove], self.labels[keep] = keep, label
                self.edges[keep] = outgoing
                removed.append(remove)
                touched.update((keep, remove))
                for key, target in self.edges[remove].items():
                    if key in outgoing:
                        a, b = self.find(outgoing[key]), self.find(target)
                        if a != b:
                            pending.append((a, b))
                    else:
                        outgoing[key] = target
        except Exception as error:
            for keep, remove, label, outgoing in reversed(journal):
                self.parent[remove] = remove
                self.labels[keep], self.edges[keep] = label, outgoing
            if not isinstance(error, MergeConflict):
                raise
            self.stats["rejected_attempts"] += 1
            self.stats["rejected_merge_seconds"] += time.perf_counter() - started
            if len(self.stats["rejected_examples"]) < 20:
                self.stats["rejected_examples"].append({"pair": [left, right], "reason": str(error),
                                                        "tentative_unions": len(journal)})
            return False

        for state in removed:
            representative = self.find(state)
            self.members[representative].update(self.members.pop(state))
            del self.labels[state]
            del self.edges[state]
            self.closed.remove(state)
        self._refresh_register(touched)
        self.stats["accepted_attempts"] += 1
        self.stats["committed_unions"] += len(removed)
        self.stats["successful_merge_seconds"] += time.perf_counter() - started
        self.history.append({"pair": [left, right], "unions": len(removed),
                             "after": len(self.labels), "inserted_prefixes": len(self.original.labels)})
        return True

    def finish(self, state):
        """Replace or register one newly completed prefix, bottom up."""
        state = self.find(state)
        if state in self.closed:
            return
        if any(self.find(target) not in self.closed for target in self.edges[state].values()):
            raise ValueError("Finish descendants before their parent")
        self.closed.add(state)
        label = self.labels[state]
        allowed = {label} if self.mode == "compatible" else ({"+", "-", "?"} if label == "?" else {label, "?"})
        candidates = sorted({node for value in allowed for node in self.register[value]})
        self.stats["label_filtered_candidates"] += len(self.registered_labels) - len(candidates)
        for candidate in candidates:
            if self.try_merge(state, candidate):
                return
        self._refresh_register({state})

    def build(self, positive, negative, validate=True):
        started = time.perf_counter()
        words = []
        for expected, samples in [("+", positive), ("-", negative)]:
            for word in samples:
                tokens = []
                for symbol, delay in word:
                    if not isinstance(symbol, str) or not symbol:
                        raise ValueError("Symbols must be nonempty strings")
                    tokens.append((symbol, region_of(delay)))
                words.append((tuple(tokens), expected))
        words.sort(key=lambda item: item[0])
        previous, path = (), [0]
        for tokens, expected in words:
            common = 0
            while common < min(len(previous), len(tokens)) and previous[common] == tokens[common]:
                common += 1
            for state in reversed(path[common + 1:]):
                self.finish(state)
            path = path[:common + 1]
            for key in tokens[common:]:
                source = path[-1]
                if self.find(source) != source or source in self.closed:
                    raise ValueError("The insertion frontier must remain unshared")
                target = self.new_state()
                self.original.edges[source][key] = target
                self.edges[source][key] = target
                path.append(target)
            terminal = path[-1]
            label = join_labels(self.original.labels[terminal], expected, "unknown")
            self.original.labels[terminal] = label
            self.labels[terminal] = label
            previous = tokens
        for state in reversed(path):
            self.finish(state)
        graph = Automaton(dict(self.labels),
                          {state: {key: self.find(target) for key, target in outgoing.items()}
                           for state, outgoing in self.edges.items()},
                          {state: set(members) for state, members in self.members.items()}, self.find(0))
        verification_started = time.perf_counter()
        if validate:
            self.original.verify(positive, negative)
            graph.check_determinism()
            graph.verify(positive, negative)
        verification_seconds = time.perf_counter() - verification_started
        metadata = {"mode": self.mode, "construction": "onthefly", "merge_order": "regional_forward",
                    "tapta_states": len(self.original.labels), "result_states": len(graph.labels),
                    "merge_history": self.history, "all_samples_correct": True if validate else None,
                    "verification_performed": validate,
                    "preserves_three_valued_function": False,
                    "verification_seconds": verification_seconds,
                    "construction_seconds": time.perf_counter() - started, **self.stats}
        return graph, self.original, metadata


def construct_onthefly(positive, negative, mode="compatible", validate=True):
    return OnTheFlyBuilder(mode).build(positive, negative, validate=validate)


def build_onthefly_3rta(positive_samples, negative_samples, merge_mode="compatible", validate=True):
    """Return the existing (Min3RTA, TDRTA) interface, including prefix provenance.

    Call synthesize_drta(drta, positive, negative) as usual; metadata selects the
    existing exact prefix encoding automatically. Existing builders are unchanged.
    """
    from Min3RTA import Min3RTA, convert_to_3DRTA
    from tAPTA import Region
    graph, original, metadata = construct_onthefly(positive_samples, negative_samples, merge_mode, validate=validate)
    model = Min3RTA()
    ordered = [graph.root] + sorted(set(graph.labels) - {graph.root})
    renumber = {state: model.create_node(is_accepting=graph.labels[state] == "+",
                                         is_rejecting=graph.labels[state] == "-") for state in ordered}
    provenance = {}
    for state in ordered:
        source = model.nodes[renumber[state]]
        provenance[source.id] = sorted(graph.members[state])
        source.is_merged = len(graph.members[state]) > 1
        for (symbol, guard), target in sorted(graph.edges[state].items()):
            source.add_transition(symbol, Region(*guard), model.nodes[renumber[target]])
    model.positive_samples, model.negative_samples = positive_samples, negative_samples
    model.original_tapta, model.merge_metadata, model.prefix_provenance = original, metadata, provenance
    model.quotient_graph = graph
    drta = convert_to_3DRTA(model)
    drta.registered_nodes = [state for state, prefixes in provenance.items() if len(prefixes) > 1]
    drta.merge_metadata, drta.prefix_provenance, drta.original_tapta = metadata, provenance, original
    group_of = {prefix: state for state, prefixes in provenance.items() for prefix in prefixes}
    drta.edge_provenance = [
        {"source_prefix": source, "target_prefix": target, "symbol": symbol,
         "region": guard, "source_group": group_of[source], "target_group": group_of[target]}
        for source, outgoing in original.edges.items() for (symbol, guard), target in sorted(outgoing.items())]
    return model, drta
