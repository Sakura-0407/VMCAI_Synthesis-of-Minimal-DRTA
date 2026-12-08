"""Independent synthesis from sample words, with no 3DRTA or quotient constraints.

The language domain uses nonnegative delays and integer guard constants. Each
observed delay belongs to its singleton integer or open unit interval. The
finite transition table can always be completed over unobserved regions without
adding states. Thus exhaustive UNSAT checks below a witness certify its minimum
state count for sample consistency within this region convention.
"""
import time
import z3
from Compatibility3RTA import region_of, build_tapta


def solve_samples(positive, negative, size, timeout_ms=10000):
    # Reject contradictory labels in one region word before querying SMT.
    build_tapta(positive, negative)
    tokens = sorted({(symbol, region_of(delay)) for word in positive + negative for symbol, delay in word})
    token_id = {token: index for index, token in enumerate(tokens)}
    solver = z3.Solver()
    solver.set(timeout=timeout_ms)
    step = z3.Function("sample_step", z3.IntSort(), z3.IntSort(), z3.IntSort())
    accepting = [z3.Bool(f"sample_accepting_{state}") for state in range(size)]
    for state in range(size):
        for token in range(len(tokens)):
            solver.add(step(state, token) >= 0, step(state, token) < size)
    prefixes = {(): z3.IntVal(0)}
    for label, words in [(True, positive), (False, negative)]:
        for word in words:
            prefix = ()
            for symbol, delay in word:
                extended = prefix + (token_id[symbol, region_of(delay)],)
                if extended not in prefixes:
                    prefixes[extended] = step(prefixes[prefix], extended[-1])
                prefix = extended
            terminal = prefixes[prefix]
            is_accepting = z3.Or(*[z3.And(terminal == state, accepting[state]) for state in range(size)])
            solver.add(is_accepting if label else z3.Not(is_accepting))
    started = time.perf_counter()
    status = solver.check()
    result = {"states": size, "status": str(status), "solve_seconds": time.perf_counter() - started,
              "constraints": len(solver.assertions()), "observed_symbol_regions": len(tokens)}
    if status == z3.unknown:
        result["reason"] = solver.reason_unknown()
    if status == z3.sat:
        model = solver.model()
        result["accepting_states"] = [state for state, var in enumerate(accepting)
                                      if z3.is_true(model.eval(var, model_completion=True))]
        result["transitions"] = [{"source": state, "symbol": symbol, "region": region,
                                   "target": model.eval(step(state, token), model_completion=True).as_long()}
                                  for state in range(size)
                                  for token, (symbol, region) in enumerate(tokens)]
    return result


def minimum_samples(positive, negative, max_states, timeout_ms=10000):
    attempts = []
    for size in range(1, max_states + 1):
        result = solve_samples(positive, negative, size, timeout_ms)
        attempts.append({key: value for key, value in result.items() if key not in {"transitions", "accepting_states"}})
        if result["status"] == "unknown":
            return {"status": "unknown", "attempts": attempts, "minimum_certified": False}
        if result["status"] == "sat":
            return {"status": "sat", "attempts": attempts, "minimum_certified": True, "model": result}
    return {"status": "unsat", "attempts": attempts, "minimum_certified": False}
