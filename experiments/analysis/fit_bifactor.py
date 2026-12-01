#!/usr/bin/env python3
"""Calibrate the bi-factor scaling law and test the identifiability theorem.

Model (Definition 2 in the paper):

    TPS(n, c) = T0 * g(c) * n^(-beta),      g(c) = c^gamma / (1 + (c/c*)^theta)

In the unsaturated regime the model is log-linear,

    log TPS = log T0 + gamma * log c - beta * log n,

so ``T0``, ``gamma`` and ``beta`` come from ordinary least squares; ``c*`` and
``theta`` are then fitted by nonlinear least squares on the full concurrency
sweep with the linear coefficients held fixed.

Also performed here:
  * the quota tests of experiment X2 (run-level, X2 runs only);
  * the empirical check of Theorem 1 by re-sampling the factorial grid along
    artificial concurrency paths log c = lambda * log n + mu (experiment X3b);
  * a comparison against the linear, single-factor, Amdahl and USL models.

Outputs (into --out): fit.json, dataset.csv, qinvariance.json,
confounding.csv, model_comparison.csv.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats
from scipy.optimize import curve_fit

SMALL_N_MAX = 9
CALIB_N_MAX = 11
LOCAL_SLOPE_NODES = (4, 7, 13, 16)
# RNM validity region n*q <= Q - Q0 (Definition 1): four-core host, one core
# assumed for the load generator and the OS.
HOST_CORES = 4.0
HEADROOM_CORES = 1.0


# --------------------------------------------------------------------------- #
# loading
# --------------------------------------------------------------------------- #

def load_records(raw_dir: Path) -> pd.DataFrame:
    rows = []
    for path in sorted(raw_dir.glob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        if rec.get("status") != "ok":
            continue
        rows.append({
            "file": path.name,
            "experiment": rec.get("experiment"),
            "n": rec["n"],
            "quota": rec["quota"],
            "c": rec["concurrency"],
            "replicate": rec.get("replicate", 0),
            "rtt_ms": rec.get("rtt_ms", 0),
            "loss_pct": rec.get("loss_pct", 0.0),
            "faulty_nodes": rec.get("faulty_nodes", 0),
            "tps": rec["tps"],
            "tps_norm": rec["tps_normalized"],
            "blocks": rec.get("load", {}).get("blocks"),
            "block_interval_mean": rec.get("load", {}).get("block_interval_mean"),
            "p_d": rec.get("detector", {}).get("p_d"),
            "p_f": rec.get("detector", {}).get("p_f"),
            "rho": rec.get("detector", {}).get("rho"),
        })
    if not rows:
        raise SystemExit(f"no successful records found in {raw_dir}")
    df = pd.DataFrame(rows)
    df = df[df["tps_norm"] > 0].copy()
    df["log_n"] = np.log(df["n"])
    df["log_c"] = np.log(df["c"])
    df["log_tps"] = np.log(df["tps_norm"])
    return df


# --------------------------------------------------------------------------- #
# OLS in log space
# --------------------------------------------------------------------------- #

def ols_logspace(df: pd.DataFrame) -> dict:
    """Fit log TPS = a + gamma*log c - beta*log n. Returns coefficients + cov."""
    X = np.column_stack([np.ones(len(df)), df["log_c"].to_numpy(),
                         -df["log_n"].to_numpy()])
    y = df["log_tps"].to_numpy()
    if len(df) <= X.shape[1]:
        raise SystemExit("not enough observations to fit three coefficients")

    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ coef
    dof = len(y) - X.shape[1]
    sigma2 = float(resid @ resid / dof)
    xtx_inv = np.linalg.inv(X.T @ X)
    cov = sigma2 * xtx_inv
    se = np.sqrt(np.diag(cov))
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - float(resid @ resid) / ss_tot if ss_tot > 0 else float("nan")

    return {
        "log_T0": float(coef[0]), "gamma": float(coef[1]), "beta": float(coef[2]),
        "se_log_T0": float(se[0]), "se_gamma": float(se[1]), "se_beta": float(se[2]),
        "sigma": float(np.sqrt(sigma2)),
        "cov": cov.tolist(),
        "r2": r2,
        "n_obs": int(len(y)),
        "dof": int(dof),
    }


def unsaturated_subset(df: pd.DataFrame) -> pd.DataFrame:
    """Keep the unsaturated c-sweep without dropping the n-sweep.

    Cutting at the empirical knee ``c <= c_peak`` alone removes the X1
    n-sweep when its fixed concurrency sits past the knee (here ``c=16``
    while ``c_peak=8``). The resulting design then has almost no variation
    in ``n``, so the OLS slope on ``log n`` is unidentified and can flip
    sign. We therefore always retain the concurrency level that spans the
    most distinct validator counts (the n-sweep reference).
    """
    by_c = df.groupby("c")["tps_norm"].median().sort_index()
    if len(by_c) < 3:
        return df
    peak_c = by_c.idxmax()
    c_ref = df.groupby("c")["n"].nunique().idxmax()
    return df[(df["c"] <= peak_c) | (df["c"] == c_ref)].copy()


def reference_quota_subset(df: pd.DataFrame, quota: float = 0.25,
                           atol: float = 1e-9) -> pd.DataFrame:
    """Restrict the bi-factor fit to the RNM reference quota."""
    sub = df[np.isclose(df["quota"].to_numpy(dtype=float), quota, atol=atol)]
    return sub if len(sub) >= 8 else df


def fit_saturation(df: pd.DataFrame, log_T0: float, gamma: float,
                   beta: float) -> dict:
    """Fit c* and theta with the linear coefficients held fixed."""
    sweep = df[df.groupby("n")["c"].transform("nunique") > 3]
    if sweep.empty:
        sweep = df
    if sweep["c"].nunique() < 4:
        return {"c_sat": float("nan"), "theta": float("nan"),
                "se_c_sat": float("nan"), "se_theta": float("nan"),
                "note": "insufficient concurrency levels"}

    c = sweep["c"].to_numpy(dtype=float)
    n = sweep["n"].to_numpy(dtype=float)
    y = sweep["tps_norm"].to_numpy(dtype=float)

    def model(_x, c_sat, theta):
        g = c ** gamma / (1.0 + (c / c_sat) ** theta)
        return np.exp(log_T0) * g * n ** (-beta)

    p0 = [max(float(np.median(c)), 1.0), max(gamma + 0.5, 1.0)]
    try:
        popt, pcov = curve_fit(model, np.zeros_like(y), y, p0=p0,
                               bounds=([1e-3, gamma + 1e-3], [1e6, 50.0]),
                               maxfev=20000)
        se = np.sqrt(np.diag(pcov))
        # Diagnostics for the weakly identified roll-off: parameter
        # correlation and AIC gain over the same model without roll-off.
        rss_full = float(((y - model(None, *popt)) ** 2).sum())
        rss_pow = float(((y - np.exp(log_T0) * c ** gamma * n ** (-beta)) ** 2)
                        .sum())
        n_obs = len(y)
        delta_aic = float(n_obs * math.log(rss_pow / rss_full) - 4.0)
        mean_by_c = {str(int(k)): float(v) for k, v in
                     sweep.groupby("c")["tps_norm"].mean().items()}

        # Pairs bootstrap over runs for the weakly identified roll-off.
        rng = np.random.default_rng(20260102)
        peaks, thetas, ok = [], [], 0
        for _ in range(1000):
            idx = rng.integers(0, n_obs, n_obs)
            cb, nb, yb = c[idx], n[idx], y[idx]
            if len(np.unique(cb)) < 4:
                continue

            def model_b(_x, c_sat, theta):
                return (np.exp(log_T0) * cb ** gamma
                        / (1.0 + (cb / c_sat) ** theta) * nb ** (-beta))
            try:
                pb, _ = curve_fit(model_b, np.zeros_like(yb), yb, p0=list(popt),
                                  bounds=([1e-3, gamma + 1e-3], [1e6, 50.0]),
                                  maxfev=5000)
            except Exception:  # noqa: BLE001
                continue
            ok += 1
            thetas.append(float(pb[1]))
            peaks.append(float(pb[0] * (gamma / (pb[1] - gamma)) ** (1 / pb[1])))
        boot = {}
        if ok >= 100:
            boot = {"sat_boot_ok": ok,
                    "sat_boot_c_peak_ci95": [float(np.percentile(peaks, 2.5)),
                                             float(np.percentile(peaks, 97.5))],
                    "sat_boot_theta_ci95": [float(np.percentile(thetas, 2.5)),
                                            float(np.percentile(thetas, 97.5))]}
        return {"c_sat": float(popt[0]), "theta": float(popt[1]),
                "se_c_sat": float(se[0]), "se_theta": float(se[1]),
                "corr_c_sat_theta": float(pcov[0, 1] / (se[0] * se[1])),
                "sat_n_obs": int(n_obs),
                "sat_delta_aic": delta_aic,
                "sat_mean_tps_by_c": mean_by_c, **boot}
    except Exception as exc:  # noqa: BLE001
        return {"c_sat": float("nan"), "theta": float("nan"),
                "se_c_sat": float("nan"), "se_theta": float("nan"),
                "note": f"nls failed: {exc}"}


# --------------------------------------------------------------------------- #
# X2: q-invariance
# --------------------------------------------------------------------------- #

def _partial_f(y: np.ndarray, restricted: np.ndarray,
               full: np.ndarray) -> dict:
    """Partial F-test of a nested restricted model against the full one."""
    def rss(X):
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        r = y - X @ coef
        return float(r @ r)

    rss_r, rss_f = rss(restricted), rss(full)
    df1 = full.shape[1] - restricted.shape[1]
    df2 = len(y) - full.shape[1]
    if df1 <= 0 or df2 <= 0 or rss_f <= 0:
        return {"f_stat": float("nan"), "df1": int(df1), "df2": int(df2),
                "p_value": float("nan"), "note": "degenerate design"}
    f_stat = ((rss_r - rss_f) / df1) / (rss_f / df2)
    return {"f_stat": float(f_stat), "df1": int(df1), "df2": int(df2),
            "p_value": float(1.0 - stats.f.cdf(f_stat, df1, df2))}


def _quota_tests(sub: pd.DataFrame, quotas: list) -> tuple[dict, dict]:
    """Interaction test (common slope, quota-specific intercepts) and joint
    test (common slope and intercept) of log TPS~ on log n across quotas."""
    y = sub["log_tps"].to_numpy()
    log_n = sub["log_n"].to_numpy()
    base = np.column_stack([np.ones(len(sub)), log_n])
    dummies = [(sub["quota"] == q).to_numpy().astype(float).reshape(-1, 1)
               for q in quotas[1:]]
    slopes = [d * log_n.reshape(-1, 1) for d in dummies]
    additive = np.hstack([base] + dummies)
    full = np.hstack([additive] + slopes)
    return _partial_f(y, additive, full), _partial_f(y, base, full)


def q_invariance(df: pd.DataFrame, host_cores: float = HOST_CORES,
                 headroom: float = HEADROOM_CORES) -> dict:
    """Quota tests on the X2 design; the unit of analysis is one run.

    ``interaction`` tests H0: common slope in log n given quota-specific
    intercepts (quota x log n interaction). ``joint`` tests H0: one law
    (slope and intercept) for all quotas, i.e. quota invariance of TPS/q.
    ``rnm`` repeats the interaction test on cells with n*q <= Q - Q0.
    """
    sub = df[df["quota"].notna()].copy()
    quotas = sorted(sub["quota"].unique())
    if len(quotas) < 2:
        return {"p_value": float("nan"), "note": "single quota level",
                "beta_by_quota": {}}

    beta_by_q = {}
    for q in quotas:
        d = sub[sub["quota"] == q]
        if d["n"].nunique() >= 2:
            slope, _, _, _, stderr = stats.linregress(d["log_n"], d["log_tps"])
            beta_by_q[str(q)] = {"beta": float(-slope), "se": float(stderr),
                                 "runs": int(len(d))}

    interaction, joint = _quota_tests(sub, quotas)
    in_rnm = sub[sub["n"] * sub["quota"] <= host_cores - headroom + 1e-9]
    rnm_interaction, _ = _quota_tests(in_rnm, quotas)
    out = dict(interaction)
    out.update({
        "test": "quota x log n interaction (common slope, quota intercepts)",
        "n_runs": int(len(sub)),
        "joint": joint,
        "rnm": dict(rnm_interaction, n_runs=int(len(in_rnm)),
                    max_nq=float(host_cores - headroom)),
        "beta_by_quota": beta_by_q,
    })
    return out


# --------------------------------------------------------------------------- #
# X3b: empirical check of Theorem 1
# --------------------------------------------------------------------------- #

def confounding_check(df: pd.DataFrame, gamma: float, beta: float,
                      lambdas=(0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0)) -> pd.DataFrame:
    """Re-sample along log c = lambda*log n + mu and fit the single-factor model.

    Theorem 1 predicts that the fitted exponent converges to gamma*lambda - beta.
    The intercept mu is chosen so the path passes through the design anchor
    (n_ref, c_ref), where c_ref is the concurrency with the richest n-sweep
    (X1) and n_ref is its median validator count. That keeps lambda=0 equal to
    the measured n-sweep rather than collapsing onto a single X3 point.
    """
    rows = []
    ns = np.array(sorted(df["n"].unique()), dtype=float)
    cs = np.array(sorted(df["c"].unique()), dtype=float)
    if len(ns) < 3 or len(cs) < 2:
        return pd.DataFrame(rows)

    c_ref = float(df.groupby("c")["n"].nunique().idxmax())
    n_ref = float(np.median(ns))
    mu = math.log(c_ref) - 0.0  # overwritten per lambda below

    for lam in lambdas:
        mu = math.log(c_ref) - lam * math.log(n_ref)
        picked = []
        for n in ns:
            target = lam * math.log(n) + mu
            c_star = float(cs[np.argmin(np.abs(np.log(cs) - target))])
            d = df[(df["n"] == n) & (np.isclose(df["c"], c_star))]
            if not d.empty:
                picked.append(d)
        if len(picked) < 3:
            continue
        sel = pd.concat(picked)
        if sel["n"].nunique() < 3:
            continue
        slope, _, r_value, _, stderr = stats.linregress(sel["log_n"],
                                                        sel["log_tps"])
        rows.append({
            "lambda": lam,
            "alpha_hat": float(slope),
            "alpha_se": float(stderr),
            "alpha_predicted": float(gamma * lam - beta),
            "r2": float(r_value ** 2),
            "points": int(len(sel)),
        })
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# model comparison
# --------------------------------------------------------------------------- #

def compare_models(df: pd.DataFrame, holdout_n: list[int]) -> pd.DataFrame:
    """Out-of-sample log-RMSE for competing scaling models."""
    train = df[~df["n"].isin(holdout_n)]
    test = df[df["n"].isin(holdout_n)]
    if train.empty or test.empty:
        return pd.DataFrame([])

    ntr, ytr = train["n"].to_numpy(float), train["tps_norm"].to_numpy(float)
    nte, yte = test["n"].to_numpy(float), test["tps_norm"].to_numpy(float)
    out = []

    def score(name, params, pred):
        err = np.log(pred) - np.log(yte)
        out.append({"model": name, "params": params,
                    "holdout_log_rmse": float(np.sqrt(np.mean(err ** 2)))})

    # Linear: throughput independent of n.
    score("linear", 1, np.full_like(nte, ytr.mean()))

    # Single factor TPS = T0 * n^alpha (the model of the first prior paper).
    slope, intercept, *_ = stats.linregress(np.log(ntr), np.log(ytr))
    score("single_factor", 2, np.exp(intercept + slope * np.log(nte)))

    # Amdahl: C(n) = n / (1 + s(n-1)); throughput per unit work.
    try:
        popt, _ = curve_fit(lambda n, T, s: T * n / (1 + s * (n - 1)),
                            ntr, ytr, p0=[ytr.mean(), 0.5],
                            bounds=([1e-9, 0], [np.inf, 1]), maxfev=20000)
        score("amdahl", 2, popt[0] * nte / (1 + popt[1] * (nte - 1)))
    except Exception:  # noqa: BLE001
        out.append({"model": "amdahl", "params": 2,
                    "holdout_log_rmse": float("nan")})

    # USL: C(n) = n / (1 + s(n-1) + k n(n-1)).
    try:
        popt, _ = curve_fit(
            lambda n, T, s, k: T * n / (1 + s * (n - 1) + k * n * (n - 1)),
            ntr, ytr, p0=[ytr.mean(), 0.1, 0.01],
            bounds=([1e-9, 0, 0], [np.inf, 1, 1]), maxfev=20000)
        score("usl", 3, popt[0] * nte /
              (1 + popt[1] * (nte - 1) + popt[2] * nte * (nte - 1)))
    except Exception:  # noqa: BLE001
        out.append({"model": "usl", "params": 3,
                    "holdout_log_rmse": float("nan")})

    # Bi-factor (this work), calibrated on the training subset only.
    fit = ols_logspace(train)
    pred = np.exp(fit["log_T0"] + fit["gamma"] * test["log_c"].to_numpy()
                  - fit["beta"] * np.log(nte))
    score("bifactor", 5, pred)

    return pd.DataFrame(out)


def characterize_detector(raw_dir: Path, df: pd.DataFrame) -> dict:
    """Pool X5 ROC curves and pick the Youden-optimal operating threshold.

    Returns p_d, p_f, rho, auc and the selected participation threshold thr.
    rho is only available at the threshold used online during the run; when the
    selected thr differs we keep the base-threshold rho if finite, else NaN
    (sizing treats non-finite rho as 0).
    """
    by_tau: dict[float, list[tuple[float, float]]] = {}
    per_run: list[dict[float, tuple[float, float]]] = []
    base_rows = df[df["p_d"].notna()]
    for path in sorted(raw_dir.glob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        if rec.get("status") != "ok":
            continue
        if float(rec.get("loss_pct") or 0.0) <= 0:
            continue
        det = rec.get("detector") or {}
        run_pts: dict[float, tuple[float, float]] = {}
        for pt in det.get("roc") or []:
            thr = float(pt["tau"])
            by_tau.setdefault(thr, []).append(
                (float(pt["p_d"]), float(pt["p_f"])))
            run_pts[thr] = (float(pt["p_d"]), float(pt["p_f"]))
        if run_pts:
            per_run.append(run_pts)

    if not by_tau:
        return {
            "p_d": float(base_rows["p_d"].mean()) if len(base_rows) else float("nan"),
            "p_f": float(base_rows["p_f"].mean()) if len(base_rows) else float("nan"),
            "rho": float(base_rows["rho"].mean()) if len(base_rows) else float("nan"),
            "auc": float("nan"),
            "thr": float("nan"),
            "runs": int(len(base_rows)),
            "note": "no ROC points; used base-threshold averages",
        }

    scored = []
    for thr, pts in by_tau.items():
        pd_ = float(np.mean([a for a, _ in pts]))
        pf_ = float(np.mean([b for _, b in pts]))
        scored.append((pd_ - pf_, thr, pd_, pf_, len(pts)))
    scored.sort(reverse=True)
    youden, thr, pd_, pf_, npts = scored[0]

    # Trapezoidal AUC over the mean ROC ordered by false-positive rate.
    def auc_of(groups: list[list[tuple[float, float]]]) -> float:
        roc = sorted(((float(np.mean([b for _, b in pts])),
                       float(np.mean([a for a, _ in pts])))
                      for pts in groups), key=lambda x: x[0])
        xs = [0.0] + [p for p, _ in roc] + [1.0]
        ys = [0.0] + [r for _, r in roc] + [1.0]
        return float(np.trapezoid(ys, xs))

    auc = auc_of(list(by_tau.values()))

    # Percentile bootstrap over runs (the unit of replication) for the AUC.
    rng = np.random.default_rng(20260101)
    boots = []
    for _ in range(2000):
        pick = rng.integers(0, len(per_run), len(per_run))
        groups: dict[float, list[tuple[float, float]]] = {}
        for i in pick:
            for thr, pt in per_run[i].items():
                groups.setdefault(thr, []).append(pt)
        boots.append(auc_of(list(groups.values())))
    auc_lo, auc_hi = (float(np.percentile(boots, 2.5)),
                      float(np.percentile(boots, 97.5)))

    rho = float(base_rows["rho"].mean()) if len(base_rows) else float("nan")
    if not np.isfinite(rho):
        # Exchangeable correlation is unidentified when flags are too rare at
        # the online base threshold; sizing then uses the independent case.
        rho = 0.0

    return {
        "p_d": pd_,
        "p_f": pf_,
        "rho": rho,
        "auc": auc,
        "auc_ci95": [auc_lo, auc_hi],
        "thr": float(thr),
        "youden": float(youden),
        "runs": int(npts),
        "note": "operating point = argmax_thr (p_d - p_f) on pooled X5 ROC",
    }


# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--in", dest="inp", type=Path, required=True)
    ap.add_argument("--out", dest="out", type=Path, required=True)
    ap.add_argument("--holdout-n", default="13,16",
                    help="validator counts held out of calibration")
    ap.add_argument("--calib-n-max", type=int, default=CALIB_N_MAX,
                    help="largest validator count in the primary RNM "
                         "calibration (n*q must leave headroom on the host "
                         "for the load generator and the OS)")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    df = load_records(args.inp)
    df.to_csv(args.out / "dataset.csv", index=False)

    clean = df[(df["loss_pct"] == 0) & (df["rtt_ms"] == 0)]
    # Bi-factor calibration at the RNM reference quota (q-invariance is
    # tested separately on the full clean set including X2 quota levels).
    # The PRIMARY fit uses only n <= calib_n_max, where n*q leaves headroom
    # on the 4-core host; the full n <= 16 fit is kept as a saturation study.
    ref = reference_quota_subset(clean, quota=0.25)
    ref_cal = ref[ref["n"] <= args.calib_n_max]
    core = unsaturated_subset(ref_cal)
    fit = ols_logspace(core)
    if fit["beta"] <= 0:
        raise SystemExit(
            f"calibrated beta={fit['beta']:.4f} <= 0 on {fit['n_obs']} points; "
            "replicated-state-machine semantics require beta > 0 — check that "
            "the n-sweep survived unsaturated_subset")
    fit.update(fit_saturation(ref_cal, fit["log_T0"], fit["gamma"],
                              fit["beta"]))
    fit["T0"] = float(np.exp(fit["log_T0"]))
    fit["n_max_measured"] = int(df["n"].max())
    fit["calibration_n_max"] = int(args.calib_n_max)
    fit["total_runs"] = int(len(df))
    fit["calibration_n_obs"] = int(fit["n_obs"])
    fit["calibration_c"] = sorted(int(x) for x in core["c"].unique())
    fit["calibration_n"] = sorted(int(x) for x in core["n"].unique())

    # Saturation study: the same fit on all counts up to n_max_measured, and
    # on small counts only, plus local slopes between the densely sampled
    # counts at the largest calibration c.
    core_full = unsaturated_subset(ref)
    full_fit = ols_logspace(core_full)
    full_fit.update(fit_saturation(ref, full_fit["log_T0"], full_fit["gamma"],
                                   full_fit["beta"]))
    full_fit["n_max"] = int(df["n"].max())
    fit["full_n_fit"] = full_fit
    small = ref[ref["n"] <= SMALL_N_MAX]
    small_fit = ols_logspace(unsaturated_subset(small))
    small_fit.update(fit_saturation(small, small_fit["log_T0"],
                                    small_fit["gamma"], small_fit["beta"]))
    small_fit["n_max"] = SMALL_N_MAX
    fit["small_n_fit"] = small_fit
    c_top = core_full[core_full["c"] == core_full["c"].max()]
    means = c_top.groupby("n")["log_tps"].mean()
    nodes = [n for n in LOCAL_SLOPE_NODES if n in means.index]
    fit["beta_local"] = {
        f"{a}-{b}": float(-(means[b] - means[a]) / (np.log(b) - np.log(a)))
        for a, b in zip(nodes, nodes[1:])}
    fit["beta_local_c"] = int(core_full["c"].max())

    # beta as a function of emulated round-trip latency (experiment X4).
    # Every RTT level, including the 0 ms baseline, is taken from the X4 runs
    # alone so that the comparison uses one design (same n grid, c, quota).
    x4 = df[(df["experiment"] == "X4") & (df["loss_pct"] == 0)]
    beta_by_rtt = {}
    for rtt, d in x4.groupby("rtt_ms"):
        if d["n"].nunique() >= 2:
            slope, *_ = stats.linregress(d["log_n"], d["log_tps"])
            beta_by_rtt[str(int(rtt))] = float(-slope)
    fit["beta_by_rtt"] = beta_by_rtt

    # Detector characteristics from X5. Prefer the ROC operating point that
    # maximises Youden's J = p_d - p_f (paper operating-point selection);
    # fall back to the per-record base threshold if no ROC is available.
    fit["detector"] = characterize_detector(args.inp, df)

    (args.out / "fit.json").write_text(json.dumps(fit, indent=2),
                                       encoding="utf-8")
    # Only X2 varies the quota at a common (n, c) design; pooling the other
    # q=0.25 campaigns would mix concurrency levels into the quota contrast.
    (args.out / "qinvariance.json").write_text(
        json.dumps(q_invariance(clean[clean["experiment"] == "X2"]), indent=2),
        encoding="utf-8")

    conf = confounding_check(clean[clean["n"] <= args.calib_n_max],
                             fit["gamma"], fit["beta"])
    conf.to_csv(args.out / "confounding.csv", index=False)

    holdout = [int(x) for x in args.holdout_n.split(",") if x.strip()]
    compare_models(clean, holdout).to_csv(args.out / "model_comparison.csv",
                                          index=False)

    print(f"beta={fit['beta']:.4f} (se {fit['se_beta']:.4f})  "
          f"gamma={fit['gamma']:.4f} (se {fit['se_gamma']:.4f})  "
          f"R2={fit['r2']:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
