# Fit a Dirichlet-process Gaussian mixture by split–merge MCMC
# (Chang & Fisher 2013) with DPMMSubClusters.jl, as a separate process.
#
# Input:  an N×D float32 .npy (e.g. UMAP 10D coordinates).
# Output: labels.npy (N, 1-based cluster ids), history.csv (per iteration:
#         time, log-likelihood, cluster count), run.json (settings).
#
# DPMMSubClusters.jl is GPL-2.0 and is not part of this repository: it is
# installed in the job environment (see deploy/k8s/bnp.sh) and only run here.
#
#   julia -p 31 scripts/dpmm_subclusters.jl --data X.npy --out DIR \
#       --alpha 1 --iters 300 --seed 0 --prior-scale 1
using Distributed
@everywhere using DPMMSubClusters, Random, LinearAlgebra
using NPZ, Statistics, Printf, Pkg

function parse_args(a)
    d = Dict("alpha" => "1", "iters" => "300", "seed" => "0", "prior-scale" => "1",
             "burnout" => "20", "init-clusters" => "1", "gt" => "")
    i = 1
    while i <= length(a)
        startswith(a[i], "--") || error("unexpected argument $(a[i])")
        d[a[i][3:end]] = a[i+1]
        i += 2
    end
    haskey(d, "data") && haskey(d, "out") || error("--data and --out are required")
    d
end

args = parse_args(ARGS)
@everywhere BLAS.set_num_threads(1)
X = Float32.(npzread(args["data"]))            # N×D
N, D = size(X)
data = Matrix(transpose(X))                    # D×N, as the package expects
mkpath(args["out"])

# Normal–inverse-Wishart prior centred on the data, as in scikit-learn's
# BayesianGaussianMixture defaults: mean prior at the data mean (κ = 1) and
# prior mean of each cluster covariance = prior_scale × the data covariance.
κ = 1.0f0
ν = Float32(D + 3)
Σ = Float32.(cov(X; dims = 1))
ψ = Float32(parse(Float64, args["prior-scale"]) * (ν - D - 1)) .* Σ
m = vec(Float32.(mean(X; dims = 1)))
prior = DPMMSubClusters.niw_hyperparams(κ, m, ν, ψ)

α = parse(Float32, args["alpha"])
seed = parse(Int, args["seed"])
gt = isempty(args["gt"]) ? nothing : vec(Int.(npzread(args["gt"])))
@printf("N=%d D=%d workers=%d alpha=%g prior_scale=%s iters=%s seed=%d\n",
        N, D, nworkers(), α, args["prior-scale"], args["iters"], seed)
t0 = time()
res = DPMMSubClusters.fit(data, prior, α; iters = parse(Int, args["iters"]),
                          init_clusters = parse(Int, args["init-clusters"]),
                          seed = seed, verbose = true,
                          burnout = parse(Int, args["burnout"]), gt = gt)
labels, clusters, weights, iter_time, nmi_hist, lik_hist, k_hist = res
elapsed = time() - t0
pkgver = first(p.version for p in values(Pkg.dependencies()) if p.name == "DPMMSubClusters")

npzwrite(joinpath(args["out"], "labels.npy"), Int32.(labels))
open(joinpath(args["out"], "history.csv"), "w") do io
    println(io, "iter,seconds,loglik,clusters", gt === nothing ? "" : ",nmi")
    for i in eachindex(k_hist)
        print(io, i, ",", iter_time[i], ",", lik_hist[i], ",", k_hist[i])
        gt === nothing || print(io, ",", nmi_hist[i])
        println(io)
    end
end
open(joinpath(args["out"], "run.json"), "w") do io
    print(io, """{"data": "$(args["data"])", "n": $N, "d": $D, "alpha": $α,
 "prior_scale": $(args["prior-scale"]), "kappa": $κ, "nu": $ν, "iters": $(args["iters"]),
 "burnout": $(args["burnout"]), "seed": $seed, "workers": $(nworkers()),
 "clusters": $(length(unique(labels))), "seconds": $(round(elapsed; digits = 1)),
 "package": "DPMMSubClusters.jl $(pkgver)", "julia": "$(VERSION)"}""")
end
@printf("done: %d clusters in %.0fs\n", length(unique(labels)), elapsed)
