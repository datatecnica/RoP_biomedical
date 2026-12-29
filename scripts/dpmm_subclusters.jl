# Fit a Dirichlet-process Gaussian mixture by split–merge MCMC
# (Chang & Fisher 2013) with DPMMSubClusters.jl, as a separate process.
#
# Input:  an N×D float32 .npy (e.g. UMAP 10D coordinates).
# Output: labels.npy (N, 1-based cluster ids), history.csv (per iteration:
#         time, log-likelihood, cluster count), run.json (settings).
#
# By default this calls DPMMSubClusters.fit, whose last 5 iterations switch to
# argmax labels and stop splits, so labels.npy is a tidied end state, not a
# posterior draw. With --snapshot-every S it runs its own loop over the same
# group_step instead: no argmax phase, the partition saved every S iterations
# to snap/labels_iNNNNNN.npy (labels.npy is the last one), history.csv written
# as it goes. Then --init-labels L.npy starts from a given partition (N labels;
# clusters are rebuilt from it and their parameters sampled), and --resume
# continues from the last snapshot in --out (history truncated to it).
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
             "burnout" => "20", "init-clusters" => "1", "gt" => "",
             "snapshot-every" => "0", "init-labels" => "", "resume" => "no")
    i = 1
    while i <= length(a)
        startswith(a[i], "--") || error("unexpected argument $(a[i])")
        if a[i] == "--resume"
            d["resume"] = "yes"; i += 1; continue
        end
        d[a[i][3:end]] = a[i+1]
        i += 2
    end
    every = parse(Int, d["snapshot-every"])
    every == 0 && (d["init-labels"] != "" || d["resume"] == "yes") &&
        error("--init-labels and --resume need --snapshot-every")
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
flush(stdout)
const M = DPMMSubClusters

# Own loop over DPMMSubClusters' group_step, set up as its dp_parallel does.
function own_loop(data, prior, α, seed, iters, burnout, every, out, init, start)
    Random.seed!(seed + 1_000_003 * (start - 1))
    Core.eval(M, quote
        global iterations = $iters; global random_seed = $(seed + 1_000_003 * (start - 1))
        global hyper_params = $prior; global initial_clusters = 1; global α = $α
        global use_verbose = false; global should_save_model = false
        global burnout_period = $burnout; global max_num_of_clusters = Inf
        global outlier_mod = 0; global outlier_hyper_params = nothing
        global use_smart_splits = false; global ground_truth = nothing
    end)
    dp = M.init_model_from_data(data)
    Core.eval(M, :(global leader_dict = get_node_leaders_dict()))
    if init === nothing
        M.init_first_clusters!(dp, 1)
    else
        c0 = M.create_first_local_cluster(dp.group)  # calls every worker: once, then copies
        for _ in 1:maximum(init)
            push!(dp.group.local_clusters, deepcopy(c0))
        end
        dp.group.labels = M.distribute(init)
        M.update_suff_stats_posterior!(dp.group)
        M.sample_clusters!(dp.group, false)
        M.broadcast_cluster_params([M.create_thin_cluster_params(x) for x in dp.group.local_clusters], [1.0])
    end
    Core.eval(M, :(@everywhere global hard_clustering = false))
    @printf("initialised: %d clusters, log posterior %.1f\n", length(dp.group.local_clusters), M.calculate_posterior(dp))
    flush(stdout)
    @sync for w in (nworkers() == 0 ? procs() : workers())
        @spawnat w M.set_parr_worker(dp.group.labels, 10)
    end
    mkpath(joinpath(out, "snap"))
    hist = open(joinpath(out, "history.csv"), start == 1 ? "w" : "a")
    start == 1 && println(hist, "iter,seconds,loglik,clusters")
    for i in start:iters
        t = time()
        M.group_step(dp.group, false, false, i == 1)
        dt = time() - t
        k = length(dp.group.local_clusters)
        println(hist, i, ",", dt, ",", M.calculate_posterior(dp), ",", k); flush(hist)
        if i % every == 0 || i == iters
            npzwrite(joinpath(out, "snap", @sprintf("labels_i%06d.npy", i)), Int32.(Array(dp.group.labels)))
        end
        i % 50 == 0 && (@printf("iter %d clusters %d %.2fs\n", i, k, dt); flush(stdout))
    end
    close(hist)
    Array(dp.group.labels)
end

function relabel(x)  # 1..K in order of first appearance
    ids = Dict{Int,Int}()
    [get!(ids, v, length(ids) + 1) for v in x]
end

every = parse(Int, args["snapshot-every"])
iters = parse(Int, args["iters"])
t0 = time()
if every == 0
    res = DPMMSubClusters.fit(data, prior, α; iters = iters,
                              init_clusters = parse(Int, args["init-clusters"]),
                              seed = seed, verbose = true,
                              burnout = parse(Int, args["burnout"]), gt = gt)
    labels, clusters, weights, iter_time, nmi_hist, lik_hist, k_hist = res
    open(joinpath(args["out"], "history.csv"), "w") do io
        println(io, "iter,seconds,loglik,clusters", gt === nothing ? "" : ",nmi")
        for i in eachindex(k_hist)
            print(io, i, ",", iter_time[i], ",", lik_hist[i], ",", k_hist[i])
            gt === nothing || print(io, ",", nmi_hist[i])
            println(io)
        end
    end
else
    start, init = 1, nothing
    snaps = isdir(joinpath(args["out"], "snap")) ? sort(filter(f -> endswith(f, ".npy"), readdir(joinpath(args["out"], "snap")))) : String[]
    if args["resume"] == "yes" && !isempty(snaps)
        last_i = parse(Int, snaps[end][9:14])
        init = relabel(vec(Int.(npzread(joinpath(args["out"], "snap", snaps[end])))))
        start = last_i + 1
        h = readlines(joinpath(args["out"], "history.csv"))
        keep = [h[1]; filter(l -> parse(Int, split(l, ",")[1]) <= last_i, h[2:end])]
        write(joinpath(args["out"], "history.csv"), join(keep, "\n") * "\n")
        @printf("resuming at iteration %d from %s\n", start, snaps[end])
    elseif args["init-labels"] != ""
        init = relabel(vec(Int.(npzread(args["init-labels"]))))
        length(init) == N || error("$(length(init)) init labels for $N points")
        @printf("starting from %s: %d clusters\n", args["init-labels"], maximum(init))
    elseif !isempty(snaps)
        error("$(args["out"]) already has snapshots: pass --resume or use a new --out")
    end
    # The start partition, kept across resumes.
    start == 1 && write(joinpath(args["out"], "init_labels.txt"), args["init-labels"])
    labels = start > iters ? init :  # snapshots already reach --iters: only write the outputs
        own_loop(data, prior, α, seed, iters, parse(Int, args["burnout"]), every, args["out"], init, start)
end
elapsed = time() - t0
pkgver = first(p.version for p in values(Pkg.dependencies()) if p.name == "DPMMSubClusters")
init_file = joinpath(args["out"], "init_labels.txt")
init_note = isfile(init_file) ? read(init_file, String) : args["init-labels"]
npzwrite(joinpath(args["out"], "labels.npy"), Int32.(labels))
open(joinpath(args["out"], "run.json"), "w") do io
    print(io, """{"data": "$(args["data"])", "n": $N, "d": $D, "alpha": $α,
 "prior_scale": $(args["prior-scale"]), "kappa": $κ, "nu": $ν, "iters": $(args["iters"]),
 "burnout": $(args["burnout"]), "seed": $seed, "workers": $(nworkers()),
 "snapshot_every": $every, "init_labels": "$(init_note)", "resumed": $(args["resume"] == "yes"),
 "final_argmax": $(every == 0),
 "clusters": $(length(unique(labels))), "seconds": $(round(elapsed; digits = 1)),
 "package": "DPMMSubClusters.jl $(pkgver)", "julia": "$(VERSION)"}""")
end
@printf("done: %d clusters in %.0fs\n", length(unique(labels)), elapsed)
