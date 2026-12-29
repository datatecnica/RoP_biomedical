"""Split R-hat across DP-mixture chains, from each fit's history.csv.

Rank-normalised split R-hat, max of bulk and folded (Vehtari et al. 2021), on the
log posterior and the active-cluster count. The last iteration is dropped: every
chain's log posterior jumps on it.

  python scripts/bnp_rhat.py output/bnp/v2026.12 \
      0.1=i3000_ps0.1_s1,i3000_ps0.1_s2 0.3=i3000_ps0.3_s1,i3000_ps0.3_s2

Chains run with --snapshot-every (scripts/dpmm_subclusters.jl) also get a
partition check, over the snapshots of the second half of the shortest chain:
ARI between chains at the same iteration, against ARI within a chain between
snapshots half that span apart. If the chains mix, the two are about equal.
R-hat then covers only the second half too: the window starts at
max(1001, half the shortest chain).
"""
import itertools
from pathlib import Path
import sys
import numpy as np
import pandas as pd
from scipy.stats import norm, rankdata


def _basic(x):
    n = x.shape[1]
    w = x.var(axis=1, ddof=1).mean()
    b = n * x.mean(axis=1).var(ddof=1)
    return np.sqrt(((n - 1) / n * w + b / n) / w)


def _z(x):
    r = rankdata(x, method="average").reshape(x.shape)
    return norm.ppf((r - 3 / 8) / (x.size + 1 / 4))


def rhat(x):
    """x: chains x draws."""
    h = x.shape[1] // 2
    s = np.vstack([x[:, :h], x[:, h:2 * h]])
    return max(_basic(_z(s)), _basic(_z(np.abs(s - np.median(s)))))


def main(folder, groups):
    print("Split R-hat (rank-normalised, max of bulk and folded; Vehtari et al. 2021) on each chain's history.csv.")
    print("Last iteration dropped: in fits without snapshots it ends the package's argmax phase, where the log posterior jumps.")
    for g in groups:
        scale, names = g.split("=", 1)
        names = names.split(",")
        if len(names) < 2:
            sys.exit(f"stop: {scale} needs at least 2 chains")
        h = [pd.read_csv(f"{folder}/{r}/history.csv").set_index("iter") for r in names]
        last = min(int(d.index.max()) for d in h)
        print(f"\nprior scale {scale}, {len(names)} chains: {', '.join(names)}")
        snap = all((Path(folder) / r / "snap").is_dir() for r in names)
        windows = (1001, 1501, 2001, 2501) if not snap else (max(1001, last // 2),)
        for lo in windows:
            if lo >= last - 1:
                continue
            for col in ("loglik", "clusters"):
                x = np.stack([d.loc[lo:last - 1, col].to_numpy() for d in h])
                fmt = "{:.0f}" if col == "loglik" else "{:.1f}"
                means = ", ".join(fmt.format(v) for v in x.mean(axis=1))
                print(f"iters {lo}-{last - 1} {col:8s} R-hat {rhat(x):.2f}  chain means: {means}")
        print(f"active clusters at iteration {last}: {[int(d.loc[last, 'clusters']) for d in h]}")
        if snap:
            partitions(folder, names, last)


def partitions(folder, names, last):
    from sklearn.metrics import adjusted_rand_score as ari
    its = sorted(set.intersection(*[
        {int(f.name[8:14]) for f in (Path(folder) / r / "snap").glob("labels_i*.npy")} for r in names]))
    its = [i for i in its if i >= last // 2 and i <= last]
    if len(its) < 3:
        print("  partitions: fewer than 3 shared snapshots in the second half")
        return
    load = lambda r, i: np.load(Path(folder) / r / "snap" / f"labels_i{i:06d}.npy").ravel()
    picks = [its[0], its[len(its) // 2], its[-1]]
    between = [ari(load(a, i), load(b, i)) for i in picks for a, b in itertools.combinations(names, 2)]
    lag = its[len(its) // 2] - its[0]
    within = [ari(load(r, its[0]), load(r, its[len(its) // 2])) for r in names] + \
             [ari(load(r, its[len(its) // 2]), load(r, its[-1])) for r in names]
    print(f"  partitions, snapshots {its[0]}-{its[-1]}: ARI between chains "
          f"{np.mean(between):.3f} (min {np.min(between):.3f}); within a chain {lag} iterations apart "
          f"{np.mean(within):.3f} (min {np.min(within):.3f})")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
