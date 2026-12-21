"""Interactive, self-contained HTML map of one named cluster partition.

Each sampled element is drawn at its Figure 3a 2D UMAP position and coloured
by its cluster (fitted in the run's own space, e.g. UMAP 10D + DP mixture).
Hover shows the element and its cluster name; the side panel lists every
cluster with its name, theme, size, source mix and centroid phrases.

    python scripts/topic_explorer.py \
        --clusters output/topics/umap10d-dpmm/biolord-clean \
        --elements path/to/elements.parquet \
        --out output/topics/umap10d-dpmm/biolord-clean/explorer.html
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f",
           "#bcbd22", "#17becf", "#aec7e8", "#ffbb78", "#98df8a", "#ff9896", "#c5b0d5", "#c49c94",
           "#f7b6d2", "#c7c7c7", "#dbdb8d", "#9edae5"]


def build(clusters: Path, elements: Path, title: str, max_chars: int) -> str:
    a = pd.read_parquet(clusters / "clusters.parquet").sort_values("row_idx").reset_index(drop=True)
    names = pd.read_csv(clusters / "names.csv").set_index("cluster")
    phrases = pd.read_csv(clusters / "phrases.csv").set_index("cluster")

    rows = a.row_idx.to_numpy()
    t = pq.read_table(elements, columns=["source_authority", "item"]).take(rows)
    el = t.to_pandas()
    if not (el.source_authority.to_numpy() == a.authority.to_numpy()).all():
        raise SystemExit("elements.parquet rows do not match the sample's sources")
    items = [("" if not isinstance(s, str) else s.replace("\n", " "))[:max_chars] for s in el["item"]]

    srcs = sorted(a.authority.unique())
    sidx = {s: i for i, s in enumerate(srcs)}
    labels = sorted(int(k) for k in a.cluster.unique())
    stale = sorted(set(names.index.astype(int)) - set(labels))
    if stale:
        raise SystemExit(f"names.csv lists clusters that clusters.parquet does not have: {stale[:10]}")
    themes = sorted(names.theme.fillna("none").unique(), key=lambda s: (s == "none", s))
    if "none" not in themes:
        themes.append("none")
    tidx = {s: i for i, s in enumerate(themes)}
    order = np.random.default_rng(0).permutation(max(labels) + 1 if labels[-1] >= 0 else 1)
    size = a.cluster.value_counts()

    def text(v) -> str:
        return v if isinstance(v, str) else ""

    cl = []
    for k in labels:
        ph = text(phrases.centroid_phrases.get(k, ""))
        ph = "; ".join(p.split(" (")[0] for p in ph.split("; ")[:8]) if ph else ""
        if k in names.index:
            r = names.loc[k]
            coh = float(r.cohesion) if pd.notna(r.cohesion) else None
            cl.append({"id": k, "name": text(r["name"]) or f"Cluster {k}",
                       "theme": tidx[text(r.theme) or "none"], "n": int(r.n), "sources": text(r.sources),
                       "cohesion": None if coh is None else round(coh, 3),
                       "mixed": r.coherence == "mixed", "phrases": ph,
                       "color": PALETTE[order[k] % len(PALETTE)]})
        else:  # noise (-1) or a cluster names.csv does not name
            cl.append({"id": k, "name": "Noise (no cluster)" if k < 0 else f"Unnamed cluster {k}",
                       "theme": tidx["none"], "n": int(size[k]), "sources": "", "cohesion": None,
                       "mixed": False, "phrases": ph,
                       "color": "#cccccc" if k < 0 else PALETTE[order[k] % len(PALETTE)]})
    data = {
        "title": title,
        "x": np.round(a.x.to_numpy(), 3).tolist(), "y": np.round(a.y.to_numpy(), 3).tolist(),
        "c": a.cluster.astype(int).tolist(), "s": [sidx[s] for s in a.authority], "item": items,
        "sources": srcs, "themes": themes, "clusters": cl,
    }
    return TEMPLATE.replace("__TITLE__", title).replace("__DATA__", json.dumps(data, separators=(",", ":"), allow_nan=False).replace("</", "<\\/"))


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#fbfbfa;--fg:#1d1d1b;--mut:#6b6b66;--line:#e4e3df;--acc:#1f4e79}
*{box-sizing:border-box}html,body{margin:0;height:100%;font:13px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--fg);background:var(--bg)}
#app{display:grid;grid-template-columns:340px 1fr;height:100vh}
aside{border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0;background:#fff}
header{padding:14px 16px 10px;border-bottom:1px solid var(--line)}
h1{font-size:15px;margin:0 0 4px}
.note{color:var(--mut);font-size:11.5px}
.ctl{padding:10px 16px;border-bottom:1px solid var(--line);display:flex;flex-direction:column;gap:8px}
input[type=search]{width:100%;padding:7px 9px;border:1px solid var(--line);border-radius:6px;font:inherit}
.row{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
select,button{font:inherit;padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:#fff;cursor:pointer}
button:hover{border-color:#bbb}
#list{overflow:auto;flex:1;min-height:0}
.cl{padding:7px 16px;border-bottom:1px solid #f1f0ed;cursor:pointer;display:grid;grid-template-columns:12px 1fr auto;gap:8px;align-items:start}
.cl:hover{background:#f6f6f3}.cl.sel{background:#eaf1f8}
.sw{width:12px;height:12px;border-radius:3px;margin-top:3px}
.cn{font-weight:500}.cm{color:var(--mut);font-size:11.5px}
.n{color:var(--mut);font-variant-numeric:tabular-nums;font-size:12px}
main{position:relative;min-width:0}
canvas{position:absolute;inset:0;width:100%;height:100%;cursor:grab}
canvas.drag{cursor:grabbing}
#tip{position:absolute;pointer-events:none;background:#fff;border:1px solid var(--line);border-radius:6px;padding:7px 9px;max-width:380px;box-shadow:0 2px 8px rgba(0,0,0,.08);display:none;font-size:12px}
#tip b{display:block}
#detail{position:absolute;right:12px;top:12px;width:340px;background:#fff;border:1px solid var(--line);border-radius:8px;padding:12px 14px;display:none;box-shadow:0 2px 10px rgba(0,0,0,.06)}
#detail h2{font-size:14px;margin:0 0 6px}
#detail dl{margin:0;display:grid;grid-template-columns:auto 1fr;gap:3px 10px;font-size:12px}
#detail dt{color:var(--mut)}#detail dd{margin:0}
#hint{position:absolute;left:12px;bottom:10px;color:var(--mut);font-size:11.5px;background:rgba(251,251,250,.85);padding:3px 6px;border-radius:4px}
.legend{display:none;flex-wrap:wrap;gap:4px 10px;font-size:11.5px}
.legend span{display:inline-flex;align-items:center;gap:4px}
.legend i{width:10px;height:10px;border-radius:2px;display:inline-block}
</style></head>
<body><div id="app">
<aside>
 <header><h1>__TITLE__</h1>
 <div class="note">Draft, for internal exploration. Element texts: RoP v2026.08, CC-BY-NC-4.0. Points sit on the Figure 3a 2D UMAP; clusters were fitted in 10D, so a cluster can look spread out in 2D. Names were written by an LLM from centroid phrases and member samples, and have not been validated.</div></header>
 <div class="ctl">
  <input id="q" type="search" placeholder="Filter clusters by name, theme or phrase…">
  <div class="row">Colour by <select id="mode"><option value="cluster">cluster</option><option value="theme">theme</option><option value="source">source</option></select>
  Sort <select id="sort"><option value="n">size</option><option value="name">name</option><option value="cohesion">cohesion</option></select>
  <button id="reset">Reset view</button></div>
  <div class="legend" id="legend"></div>
  <div class="note" id="count"></div>
 </div>
 <div id="list"></div>
</aside>
<main><canvas id="cv"></canvas><div id="tip"></div><div id="detail"></div>
<div id="hint">Scroll to zoom · drag to pan · click a point or a cluster to select it · Esc to clear</div></main>
</div>
<script id="data" type="application/json">__DATA__</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
const N=D.x.length, C=new Map(D.clusters.map(c=>[c.id,c]));
const TH=['#0072B2','#E69F00','#009E73','#CC79A7','#56B4E9','#D55E00','#882255','#999933','#44AA99','#332288','#AA4499','#661100','#BBBBBB'];
const SRC=['#1f77b4','#ff7f0e','#2ca02c','#d62728','#9467bd','#8c564b','#e377c2','#7f7f7f','#bcbd22','#17becf','#aec7e8','#ffbb78','#98df8a','#ff9896','#c5b0d5','#c49c94','#f7b6d2','#dbdb8d','#9edae5','#393b79','#637939','#8c6d31','#843c39','#7b4173'];
const cv=document.getElementById('cv'),ctx=cv.getContext('2d'),tip=document.getElementById('tip'),det=document.getElementById('detail');
let sel=null,mode='cluster',filt=null;
// view
let xs=[...D.x].sort((a,b)=>a-b),ys=[...D.y].sort((a,b)=>a-b);
const q=(a,p)=>a[Math.floor(p*(a.length-1))];
const bx=[q(xs,.003),q(xs,.997)],by=[q(ys,.003),q(ys,.997)];
let W,H,dpr,sc,ox,oy;
function fit(x0,x1,y0,y1,pad=40){sc=Math.min((W-2*pad)/(x1-x0),(H-2*pad)/(y1-y0));ox=W/2-sc*(x0+x1)/2;oy=H/2+sc*(y0+y1)/2;}
function resize(){dpr=window.devicePixelRatio||1;W=cv.clientWidth;H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;if(sc===undefined)fit(bx[0],bx[1],by[0],by[1]);draw();}
const px=i=>ox+sc*D.x[i],py=i=>oy-sc*D.y[i];
// cluster medians
const med=new Map();{const g=new Map();for(let i=0;i<N;i++){const c=D.c[i];if(!g.has(c))g.set(c,[[],[]]);g.get(c)[0].push(D.x[i]);g.get(c)[1].push(D.y[i]);}
 for(const [c,[a,b]] of g){a.sort((u,v)=>u-v);b.sort((u,v)=>u-v);med.set(c,[q(a,.5),q(b,.5),q(a,.05),q(a,.95),q(b,.05),q(b,.95)]);}}
function color(i){const c=C.get(D.c[i]);if(mode==='theme')return TH[c.theme%TH.length];if(mode==='source')return SRC[D.s[i]%SRC.length];return c.color;}
function draw(){ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
 const r=Math.max(1,Math.min(4,sc/25)),groups=new Map(),dim=[];
 for(let i=0;i<N;i++){const x=px(i),y=py(i);if(x<-5||y<-5||x>W+5||y>H+5)continue;
  const on=(sel===null||D.c[i]===sel)&&(filt===null||filt.has(D.c[i]));
  if(!on){dim.push(i);continue;}const k=color(i);if(!groups.has(k))groups.set(k,[]);groups.get(k).push(i);}
 ctx.fillStyle='#dcdcd8';for(const i of dim)ctx.fillRect(px(i)-r/2,py(i)-r/2,r,r);
 const rr=sel!==null?r+1:r;
 for(const [k,a] of groups){ctx.fillStyle=k;for(const i of a)ctx.fillRect(px(i)-rr/2,py(i)-rr/2,rr,rr);}
 labels();}
function labels(){ctx.font='11px system-ui,sans-serif';ctx.textAlign='center';ctx.textBaseline='middle';
 const shown=[];const cs=[...D.clusters].filter(c=>filt===null||filt.has(c.id)).sort((a,b)=>b.n-a.n);
 const budget=sel!==null?1:Math.min(cs.length,Math.round(25*Math.max(1,sc/ (W/(bx[1]-bx[0])))));
 for(const c of cs){if(shown.length>=budget)break;if(sel!==null&&c.id!==sel)continue;const m=med.get(c.id);
  const x=ox+sc*m[0],y=oy-sc*m[1];if(x<0||y<0||x>W||y>H)continue;const w=ctx.measureText(c.name).width+8;
  const box=[x-w/2,y-8,w,16];if(shown.some(b=>!(box[0]+box[2]<b[0]||b[0]+b[2]<box[0]||box[1]+box[3]<b[1]||b[1]+b[3]<box[1])))continue;
  shown.push(box);ctx.fillStyle='rgba(255,255,255,.85)';ctx.fillRect(...box);ctx.fillStyle='#1d1d1b';ctx.fillText(c.name,x,y);}}
// hover via grid
let grid=null,gsz=8;
function buildGrid(){grid=new Map();for(let i=0;i<N;i++){const x=px(i),y=py(i);if(x<0||y<0||x>W||y>H)continue;const k=(x/gsz|0)+','+(y/gsz|0);if(!grid.has(k))grid.set(k,[]);grid.get(k).push(i);}}
function nearest(mx,my){if(!grid)buildGrid();let best=-1,bd=100;const gx=mx/gsz|0,gy=my/gsz|0;
 for(let a=-1;a<=1;a++)for(let b=-1;b<=1;b++){const l=grid.get((gx+a)+','+(gy+b));if(!l)continue;for(const i of l){
  if(sel!==null&&D.c[i]!==sel)continue;if(filt!==null&&!filt.has(D.c[i]))continue;const d=(px(i)-mx)**2+(py(i)-my)**2;if(d<bd){bd=d;best=i;}}}return best;}
const esc=s=>String(s).replace(/[&<>"]/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]));
let drag=null;
cv.addEventListener('mousemove',e=>{const r=cv.getBoundingClientRect(),mx=e.clientX-r.left,my=e.clientY-r.top;
 if(drag){ox+=mx-drag[0];oy+=my-drag[1];drag=[mx,my,true];grid=null;draw();tip.style.display='none';return;}
 const i=nearest(mx,my);if(i<0){tip.style.display='none';return;}const c=C.get(D.c[i]);
 tip.innerHTML=`<b>${esc(D.item[i]||'(no name)')}</b><span style="color:#6b6b66">${esc(D.sources[D.s[i]])}</span><br>Cluster ${c.id}: ${esc(c.name)}`;
 tip.style.display='block';tip.style.left=Math.min(mx+14,W-390)+'px';tip.style.top=(my+14)+'px';});
cv.addEventListener('mouseleave',()=>tip.style.display='none');
cv.addEventListener('mousedown',e=>{const r=cv.getBoundingClientRect();drag=[e.clientX-r.left,e.clientY-r.top,false];cv.classList.add('drag');});
window.addEventListener('mouseup',e=>{if(!drag)return;const moved=drag[2];drag=null;cv.classList.remove('drag');
 if(!moved&&e.target===cv){const r=cv.getBoundingClientRect();const i=nearest(e.clientX-r.left,e.clientY-r.top);select(i<0?null:D.c[i],false);}});
cv.addEventListener('wheel',e=>{e.preventDefault();const r=cv.getBoundingClientRect(),mx=e.clientX-r.left,my=e.clientY-r.top,f=Math.exp(-e.deltaY*.0015);
 ox=mx-(mx-ox)*f;oy=my-(my-oy)*f;sc*=f;grid=null;draw();},{passive:false});
window.addEventListener('keydown',e=>{if(e.key==='Escape')select(null,false);});
function select(id,zoom){sel=id;grid=null;
 document.querySelectorAll('.cl').forEach(el=>el.classList.toggle('sel',+el.dataset.id===id));
 if(id===null){det.style.display='none';draw();return;}const c=C.get(id),m=med.get(id);
 if(zoom){fit(m[2],m[3],m[4],m[5],120);}
 det.innerHTML=`<h2>${esc(c.name)}</h2><dl><dt>Cluster</dt><dd>${c.id}${c.mixed?' (mixed topics)':''}</dd><dt>Theme</dt><dd>${esc(D.themes[c.theme])}</dd>
 <dt>Elements</dt><dd>${c.n.toLocaleString()} in the sample</dd><dt>Cohesion</dt><dd>${c.cohesion??'—'}</dd><dt>Sources</dt><dd>${esc(c.sources)}</dd><dt>Centroid phrases</dt><dd>${esc(c.phrases)}</dd></dl>`;
 det.style.display='block';draw();
 const el=document.querySelector(`.cl[data-id="${id}"]`);if(el)el.scrollIntoView({block:'nearest'});}
function renderList(){const s=document.getElementById('q').value.trim().toLowerCase(),key=document.getElementById('sort').value;
 let cs=D.clusters.filter(c=>!s||(c.name+' '+D.themes[c.theme]+' '+c.phrases+' '+c.sources).toLowerCase().includes(s));
 filt=s?new Set(cs.map(c=>c.id)):null;
 cs.sort(key==='name'?(a,b)=>a.name.localeCompare(b.name):key==='cohesion'?(a,b)=>b.cohesion-a.cohesion:(a,b)=>b.n-a.n);
 document.getElementById('list').innerHTML=cs.map(c=>`<div class="cl${c.id===sel?' sel':''}" data-id="${c.id}"><span class="sw" style="background:${mode==='theme'?TH[c.theme%TH.length]:c.color}"></span>
 <div><div class="cn">${esc(c.name)}</div><div class="cm">${esc(D.themes[c.theme])} · ${esc(c.sources.split(';').slice(0,2).join(';'))}</div></div><span class="n">${c.n.toLocaleString()}</span></div>`).join('');
 document.getElementById('count').textContent=`${cs.length} of ${D.clusters.length} clusters · ${N.toLocaleString()} elements`;
 grid=null;draw();}
document.getElementById('list').addEventListener('click',e=>{const el=e.target.closest('.cl');if(!el)return;const id=+el.dataset.id;select(sel===id?null:id,sel!==id);});
document.getElementById('q').addEventListener('input',renderList);
document.getElementById('sort').addEventListener('change',renderList);
document.getElementById('mode').addEventListener('change',e=>{mode=e.target.value;const lg=document.getElementById('legend');
 if(mode==='cluster'){lg.style.display='none';}else{const names=mode==='theme'?D.themes:D.sources,pal=mode==='theme'?TH:SRC;
  lg.innerHTML=names.map((n,i)=>`<span><i style="background:${pal[i%pal.length]}"></i>${esc(n)}</span>`).join('');lg.style.display='flex';}
 renderList();});
document.getElementById('reset').addEventListener('click',()=>{fit(bx[0],bx[1],by[0],by[1]);grid=null;draw();});
window.addEventListener('resize',()=>{grid=null;resize();});
resize();renderList();
</script></body></html>
"""


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--clusters", required=True, help="cluster output dir with clusters.parquet, names.csv, phrases.csv")
    p.add_argument("--elements", required=True, help="the release's elements.parquet (row-aligned)")
    p.add_argument("--out", required=True)
    p.add_argument("--title", default="RoP topic map: BioLORD-clean, UMAP 10D + DP mixture (draft)")
    p.add_argument("--max-chars", type=int, default=90, help="truncate element names in the hover text")
    a = p.parse_args()
    html = build(Path(a.clusters), Path(a.elements), a.title, a.max_chars)
    Path(a.out).write_text(html, encoding="utf-8")
    print(f"Wrote {a.out} ({len(html) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
