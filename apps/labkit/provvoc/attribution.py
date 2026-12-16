"""Attribution by removal: Shapley values over a value function, a counterfactual test, and multiple-test control.

Every explanation in PROV-VOC is a removal-based explanation (Covert et al., JMLR 2021) with three stated choices:
how an input is removed (its text is cut from the replayed prompt or the evidence list), which behavior is measured
(the value function, recorded with each Attribution), and how the influence is summarized (the Shapley value of
the input). The value of the empty set is the baseline (Baseline Shapley, Sundararajan and Najmi, ICML 2020).

Up to EXACT inputs, every subset is evaluated and the values are exact. Above it, the values are estimated by
permutation sampling (Castro et al., Computers & Operations Research 2009), which keeps the efficiency property in
each sampled order; the method string recorded with each Attribution states which of the two was used.
"""

import itertools
import math
import random

EXACT = 8


def exact(n, value):
    """Shapley values of n players; value(frozenset of player indexes) -> float, called once per subset."""
    v = {frozenset(s): value(frozenset(s)) for k in range(n + 1) for s in itertools.combinations(range(n), k)}
    phi = []
    for i in range(n):
        others = [j for j in range(n) if j != i]
        total = 0.0
        for k in range(n):
            w = math.factorial(k) * math.factorial(n - k - 1) / math.factorial(n)
            for s in itertools.combinations(others, k):
                total += w * (v[frozenset(s) | {i}] - v[frozenset(s)])
        phi.append(total)
    return phi, v


def sampled(n, value, permutations=64, seed=0):
    """Permutation-sampling estimate: the mean marginal contribution of each player over random orders."""
    rng = random.Random(seed)
    cache = {}

    def v(s):
        if s not in cache:
            cache[s] = value(s)
        return cache[s]

    phi = [0.0] * n
    for _ in range(permutations):
        order = list(range(n))
        rng.shuffle(order)
        before = frozenset()
        for i in order:
            after = before | {i}
            phi[i] += v(after) - v(before)
            before = after
    return [x / permutations for x in phi], cache


def shapley(n, value, permutations=64):
    """Exact values up to EXACT players, permutation sampling above; returns (phi, values, method)."""
    if n <= EXACT:
        phi, v = exact(n, value)
        return phi, v, f"exact Shapley over {n} inputs"
    phi, v = sampled(n, value, permutations)
    return phi, v, f"Shapley by permutation sampling over {n} inputs, {permutations} permutations"


def subsets(n, permutations=64, seed=0):
    """The subsets that shapley() will evaluate, so their replays can be fetched together beforehand."""
    if n <= EXACT:
        return [frozenset(s) for k in range(n + 1) for s in itertools.combinations(range(n), k)]
    rng, out = random.Random(seed), {frozenset()}
    for _ in range(permutations):
        order = list(range(n))
        rng.shuffle(order)
        before = frozenset()
        for i in order:
            before = before | {i}
            out.add(before)
    return sorted(out, key=lambda s: (len(s), sorted(s)))


def fisher(a, b, c, d):
    """Two-sided Fisher exact test on the 2x2 table [[a, b], [c, d]]."""
    n, row, col = a + b + c + d, a + b, a + c

    def p(x):
        return math.comb(col, x) * math.comb(n - col, row - x) / math.comb(n, row)

    observed = p(a)
    lo, hi = max(0, row + col - n), min(row, col)
    return min(1.0, sum(p(x) for x in range(lo, hi + 1) if p(x) <= observed * (1 + 1e-9)))


def permutation(xs, ys):
    """Exact two-sided permutation test on the difference of means of two samples."""
    pooled, k = xs + ys, len(xs)
    observed = abs(sum(xs) / k - sum(ys) / len(ys))
    splits = list(itertools.combinations(range(len(pooled)), k))
    hits = 0
    for idx in splits:
        a = [pooled[i] for i in idx]
        b = [pooled[i] for i in range(len(pooled)) if i not in idx]
        if abs(sum(a) / len(a) - sum(b) / len(b)) >= observed - 1e-12:
            hits += 1
    return hits / len(splits)


def benjamini_hochberg(pvalues):
    """Adjusted p-values controlling the false discovery rate over one family of tests (Benjamini and Hochberg 1995)."""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    adjusted, running = [0.0] * m, 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        running = min(running, pvalues[i] * m / rank)
        adjusted[i] = min(1.0, running)
    return adjusted
