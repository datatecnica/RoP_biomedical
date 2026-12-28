"""Compare a partition from an earlier release (figure_topics.py `cluster` output:
clusters.parquet with row_idx into that release, names.csv) with DP-mixture fits of a
later release (topic_bnp.py), on the elements both releases share.

Elements are matched by their source's own code: OMOP by concept_id (canonical_concept_id
of OMOP rows), other sources by source_authority + source_code, and, for non-OMOP elements
left over, by source_authority + lower-cased name (v2026.08 NINDS codes are malformed).
rop_id cannot be used: v2026.08 left it empty for most rows.

Writes to <out>: old_vi_vs_new_summary.csv (AMI, ARI, nesting per fit),
old_vi_vs_new_crosswalk.csv (each old cluster: where its elements went in the first fit),
new_vs_old_vi_crosswalk.csv (each new cluster with >= 50 matched elements: which old
clusters it draws on).

    python scripts/topic_compare_releases.py <old cluster dir> <old elements.parquet> \\
        <select dir> <out> name=<fit dir> [name=<fit dir> ...]
"""
import sys, json, numpy as np, pandas as pd, duckdb
from sklearn.metrics import adjusted_mutual_info_score as ami, adjusted_rand_score as ari
old_dir, old_el, sel, out = sys.argv[1:5]
fits = dict(kv.split("=", 1) for kv in sys.argv[5:])
a = pd.read_parquet(f"{old_dir}/clusters.parquet")
names = pd.read_csv(f"{old_dir}/names.csv").set_index("cluster")
KEY = """CASE WHEN source_authority = 'OMOP' THEN 'OMOP:' || canonical_concept_id::BIGINT::VARCHAR
                ELSE source_authority || ':' || coalesce(source_code, '') END AS key,
           source_authority || ':' || lower(trim(coalesce(item, ''))) AS name_key"""
o = duckdb.sql(f"SELECT {KEY} FROM read_parquet('{old_el}', file_row_number=true) ORDER BY file_row_number").df()
a["key"] = o.key.to_numpy()[a.row_idx.to_numpy()]
a["name_key"] = o.name_key.to_numpy()[a.row_idx.to_numpy()]
b = json.load(open(f"{sel}/select.json"))["bundle"]
new = duckdb.sql(f"SELECT {KEY}, source_authority AS auth FROM read_parquet('{b}/elements.parquet', file_row_number=true) ORDER BY file_row_number").df()
inv = np.load(f"{sel}/inverse.npy")
for k, f in fits.items():
    new[k] = np.load(f"{f}/labels_rows.npy")
new = new[inv >= 0]
m1 = a.merge(new.drop_duplicates("key").drop(columns="name_key"), on="key", how="inner")
rest = a[~a.row_idx.isin(m1.row_idx) & (a.authority != "OMOP")]
m2 = rest.merge(new[new.auth != "OMOP"].drop_duplicates("name_key").drop(columns="key"), on="name_key", how="inner")
m = pd.concat([m1, m2], ignore_index=True).drop_duplicates("row_idx")
if len(m) < 0.5 * len(a):
    raise SystemExit(f"only {len(m)} of {len(a)} old elements matched; check the keys")
print(json.dumps({"old_sample": len(a), "matched": len(m), "by_code": len(m1), "by_name": len(m2),
                  "unmatched_by_source": a[~a.row_idx.isin(m.row_idx)].authority.value_counts().to_dict()}))
rows = []
def nest(p, q): return float(pd.crosstab(p, q).max(axis=1).sum() / len(p))
for k in fits:
    r = {"new": k, "old_clusters": m.cluster.nunique(), "new_clusters_hit": m[k].nunique(),
         "ami": ami(m.cluster, m[k]), "ari": ari(m.cluster, m[k]),
         "old_within_new": nest(m.cluster, m[k]), "new_within_old": nest(m[k], m.cluster)}
    print(json.dumps({x: (round(y, 4) if isinstance(y, float) else y) for x, y in r.items()})); rows.append(r)
pd.DataFrame(rows).round(4).to_csv(f"{out}/old_vi_vs_new_summary.csv", index=False)
# crosswalk for the main fit
k = list(fits)[0]
ct = pd.crosstab(m.cluster, m[k])
cw = []
for c, row in ct.iterrows():
    tot = row.sum(); top = row.sort_values(ascending=False)
    n_new_80 = int((top.cumsum() / tot < 0.8).sum() + 1)
    cw.append({"old_cluster": c, "old_name": names.name.get(c), "old_theme": names.theme.get(c), "matched": int(tot),
               "top_new": int(top.index[0]), "top_share": round(top.iloc[0] / tot, 3),
               "new_clusters_for_80pct": n_new_80,
               "top3": "; ".join(f"{i}:{v / tot:.0%}" for i, v in top.head(3).items())})
cw = pd.DataFrame(cw).sort_values("matched", ascending=False)
cw.to_csv(f"{out}/old_vi_vs_new_crosswalk.csv", index=False)
# new clusters: how many old clusters they draw from (only new clusters with >=50 matched elements)
ctn = pd.crosstab(m[k], m.cluster)
nw = []
for c, row in ctn.iterrows():
    tot = row.sum()
    if tot < 50: continue
    top = row.sort_values(ascending=False)
    nw.append({"new_cluster": c, "matched": int(tot), "top_old": int(top.index[0]), "top_old_name": names.name.get(top.index[0]),
               "top_share": round(top.iloc[0] / tot, 3), "old_clusters_for_80pct": int((top.cumsum() / tot < 0.8).sum() + 1),
               "top3_old": "; ".join(f"{names.name.get(i, i)}:{v / tot:.0%}" for i, v in top.head(3).items())})
nw = pd.DataFrame(nw).sort_values("matched", ascending=False)
nw.to_csv(f"{out}/new_vs_old_vi_crosswalk.csv", index=False)
q = lambda s: s.describe(percentiles=[.25, .5, .75]).round(3).to_dict()
print("old cluster -> share in its top new cluster", q(cw.top_share))
print("old clusters: new clusters needed for 80%", cw.new_clusters_for_80pct.value_counts().sort_index().head(10).to_dict())
print("old clusters mostly kept (top share >= 0.8):", int((cw.top_share >= .8).sum()), "of", len(cw))
print("new cluster -> share from its top old cluster", q(nw.top_share))
print("new clusters (>=50 matched) mostly inside one old cluster (>=0.8):", int((nw.top_share >= .8).sum()), "of", len(nw))
# how often do two old clusters land mostly in the same new cluster (merges)
merged = cw[cw.top_share >= .5].groupby("top_new").old_cluster.count()
print("new clusters that take >=50% of two or more old clusters:", int((merged >= 2).sum()))
print("by old theme: median share kept in top new cluster")
print(cw.groupby("old_theme").agg(clusters=("old_cluster", "size"), median_top_share=("top_share", "median"),
      median_new_for_80=("new_clusters_for_80pct", "median")).sort_values("clusters", ascending=False).to_string())
