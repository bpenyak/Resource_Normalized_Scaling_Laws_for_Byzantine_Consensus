#!/usr/bin/env python3
"""Emit ``numbers.tex`` from the analysis outputs.

Every numeric value quoted in the manuscript flows through this file. Nothing is
transcribed by hand, and any value the pipeline could not produce is written as
a visible ``\\TODO`` marker so that it cannot silently reach the submitted PDF.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pandas as pd

HEADER = r"""%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%
%% numbers.tex -- AUTO-GENERATED. DO NOT EDIT BY HAND.
%%
%% Regenerate with:
%%     python experiments/analysis/emit_numbers_tex.py \
%%            --in data/processed --out numbers.tex
%%
%% Any macro that still expands to a \TODO marker means the corresponding
%% quantity was not produced by the analysis pipeline.
%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%
"""


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def load_csv(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path)
    except Exception:  # noqa: BLE001
        return pd.DataFrame()


class Emitter:
    def __init__(self) -> None:
        self.lines: list[str] = [HEADER]
        self.missing: list[str] = []

    def section(self, title: str) -> None:
        self.lines.append("")
        self.lines.append(f"%--- {title} " + "-" * max(0, 76 - len(title)))

    def num(self, macro: str, value, fmt: str = "{:.3f}",
            todo: str | None = None) -> None:
        if value is None or (isinstance(value, float) and not math.isfinite(value)):
            self.missing.append(macro)
            body = rf"\TODO{{{todo or macro}}}"
        else:
            body = fmt.format(value)
        self.lines.append(rf"\newcommand{{\{macro}}}{{{body}}}")

    def raw(self, macro: str, text: str | None, todo: str | None = None) -> None:
        if not text:
            self.missing.append(macro)
            text = rf"\TODO{{{todo or macro}}}"
        self.lines.append(rf"\newcommand{{\{macro}}}{{{text}}}")

    def render(self) -> str:
        return "\n".join(self.lines) + "\n"


def pct(x: float | None) -> float | None:
    return None if x is None else 100.0 * x


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--in", dest="inp", type=Path, required=True)
    ap.add_argument("--out", dest="out", type=Path, required=True)
    ap.add_argument("--core-hours", type=float, default=None,
                    help="measured CI core-hours; omit to leave a TODO")
    args = ap.parse_args()

    fit = load_json(args.inp / "fit.json")
    qinv = load_json(args.inp / "qinvariance.json")
    cov = load_json(args.inp / "coverage.json")
    sizing = load_json(args.inp / "sizing.json")
    conf = load_csv(args.inp / "confounding.csv")
    abl = load_csv(args.inp / "sizing_ablation.csv")
    cmp = load_csv(args.inp / "model_comparison.csv")

    e = Emitter()

    # -- bi-factor calibration -------------------------------------------------
    e.section("bi-factor calibration (X1, X3)")
    e.num("resBeta", fit.get("beta"), todo="beta")
    e.num("resBetaSE", fit.get("se_beta"), todo="se(beta)")
    e.num("resGamma", fit.get("gamma"), todo="gamma")
    e.num("resGammaSE", fit.get("se_gamma"), todo="se(gamma)")
    e.num("resCsat", fit.get("c_sat"), "{:.1f}", todo="c*")
    e.num("resCsatSE", fit.get("se_c_sat"), "{:.1f}", todo="se(c*)")
    e.num("resTheta", fit.get("theta"), todo="theta")
    e.num("resThetaSE", fit.get("se_theta"), "{:.2f}", todo="se(theta)")
    e.num("resCsatThetaCorr", fit.get("corr_c_sat_theta"), "{:.2f}",
          todo="corr(c*,theta)")
    e.num("resSatRuns", fit.get("sat_n_obs"), "{:.0f}", todo="sat runs")
    e.num("resSatDeltaAIC", fit.get("sat_delta_aic"), "{:.1f}",
          todo="dAIC roll-off")
    _g, _th, _cs = fit.get("gamma"), fit.get("theta"), fit.get("c_sat")
    # Vertex (in n) of the predictive variance V(n) = u'Cu + sigma^2, a convex
    # quadratic in log n for u = (1, log c, -log n), at the operating c.
    _cov = fit.get("cov")
    _co = sizing.get("concurrency")
    if _cov and _co:
        _x = math.log(float(_co))
        _b = -2.0 * (_cov[0][2] + _x * _cov[1][2])
        _cq = _cov[2][2]
        e.num("resVertexN", math.exp(-_b / (2.0 * _cq)) if _cq > 0 else None,
              "{:.1f}", todo="V-hat vertex in n")
    else:
        e.num("resVertexN", None, todo="V-hat vertex in n")
    e.num("resCpeak", None if None in (_g, _th, _cs) or _th <= _g
          else _cs * (_g / (_th - _g)) ** (1.0 / _th), "{:.0f}", todo="c peak")
    _pk = fit.get("sat_boot_c_peak_ci95") or [None, None]
    _tk = fit.get("sat_boot_theta_ci95") or [None, None]
    e.num("resCpeakLo", _pk[0], "{:.0f}", todo="c peak CI low")
    e.num("resCpeakHi", _pk[1], "{:.0f}", todo="c peak CI high")
    e.num("resThetaLo", _tk[0], "{:.1f}", todo="theta CI low")
    e.num("resThetaHi", _tk[1], "{:.1f}", todo="theta CI high")
    _mc = fit.get("sat_mean_tps_by_c") or {}
    e.num("resTpsCthirtytwo", _mc.get("32"), "{:.0f}", todo="TPS c=32")
    e.num("resTpsCsixtyfour", _mc.get("64"), "{:.0f}", todo="TPS c=64")
    e.num("resTzero", fit.get("T0"), "{:.1f}", todo="T0")
    e.num("resRsq", fit.get("r2"), todo="R2")
    e.num("resSigmaRes", fit.get("sigma"), todo="sigma")
    e.num("resCalibNobs", fit.get("calibration_n_obs"), "{:.0f}",
          todo="calibration n_obs")

    # -- confounding check (Theorem 1) ----------------------------------------
    e.section("confounding check (Theorem 1)")
    beta = fit.get("beta")
    gamma = fit.get("gamma")
    if (isinstance(beta, (int, float)) and isinstance(gamma, (int, float))
            and math.isfinite(beta) and math.isfinite(gamma) and gamma > 0):
        e.num("resLambda", beta / gamma, "{:.2f}")  # predicted sign-change
    else:
        e.num("resLambda", None, todo="beta/gamma")
    if not conf.empty:
        # Prefer the lambda=1 path (load scaled with n): the classical confound.
        row1 = conf.loc[(conf["lambda"] - 1.0).abs().idxmin()]
        e.num("resAlphaHat", float(row1["alpha_hat"]))
        e.num("resAlphaPred", float(row1["alpha_predicted"]))
        for lam, tag in ((0.0, "Lzero"), (1.0, "Lone")):
            hit = conf.loc[(conf["lambda"] - lam).abs() < 1e-9]
            e.num(f"resAlphaHat{tag}",
                  float(hit.iloc[0]["alpha_hat"]) if len(hit) else None,
                  todo=f"alpha(lambda={lam:g})")
            e.num(f"resAlphaPred{tag}",
                  float(hit.iloc[0]["alpha_predicted"]) if len(hit) else None,
                  todo=f"gamma*lambda-beta (lambda={lam:g})")
            e.num(f"resAlphaSe{tag}",
                  float(hit.iloc[0]["alpha_se"]) if len(hit) else None,
                  "{:.2f}", todo=f"SE alpha (lambda={lam:g})")
            e.num(f"resAlphaPts{tag}",
                  float(hit.iloc[0]["points"]) if len(hit) else None,
                  "{:.0f}", todo=f"points (lambda={lam:g})")
    else:
        e.num("resAlphaHat", None, todo="alpha-hat")
        e.num("resAlphaPred", None, todo="gamma*lambda-beta")
        for tag in ("Lzero", "Lone"):
            e.num(f"resAlphaHat{tag}", None, todo=f"alpha {tag}")
            e.num(f"resAlphaPred{tag}", None, todo=f"pred {tag}")
            e.num(f"resAlphaSe{tag}", None, todo=f"se {tag}")
            e.num(f"resAlphaPts{tag}", None, todo=f"pts {tag}")

    # Model-comparison holdout log-RMSE (X8 ablation costs are separate).
    e.section("model comparison holdout log-RMSE")
    def rmse(model: str):
        if cmp.empty or "holdout_log_rmse" not in cmp.columns:
            return None
        sel = cmp[cmp["model"] == model]["holdout_log_rmse"]
        return float(sel.iloc[0]) if len(sel) and math.isfinite(sel.iloc[0]) else None
    e.num("resRmseLinear", rmse("linear"), todo="rmse-linear")
    e.num("resRmseSingle", rmse("single_factor"), todo="rmse-single")
    e.num("resRmseUsl", rmse("usl"), todo="rmse-usl")
    e.num("resRmseOurs", rmse("bifactor"), todo="rmse-bifactor")

    # -- q-invariance ----------------------------------------------------------
    e.section("q-invariance (X2)")
    by_q = qinv.get("beta_by_quota", {}) or {}

    def beta_at(q: str):
        for key, val in by_q.items():
            if abs(float(key) - float(q)) < 1e-9:
                return val.get("beta")
        return None

    e.num("resBetaQlow", beta_at("0.20"), todo="beta(q=0.20)")
    e.num("resBetaQmid", beta_at("0.25"), todo="beta(q=0.25)")
    e.num("resBetaQhigh", beta_at("0.33"), todo="beta(q=0.33)")
    e.num("resQinvP", qinv.get("p_value"), todo="p-value")
    e.num("resQinvF", qinv.get("f_stat"), "{:.2f}", todo="X2 F statistic")
    e.num("resQinvDfOne", qinv.get("df1"), "{:.0f}", todo="X2 df1")
    e.num("resQinvDfTwo", qinv.get("df2"), "{:.0f}", todo="X2 df2")
    e.num("resXtwoRuns", qinv.get("n_runs"), "{:.0f}", todo="X2 runs")
    joint = qinv.get("joint", {}) or {}
    e.num("resQinvJointP", joint.get("p_value"), todo="X2 joint p-value")
    e.num("resQinvJointF", joint.get("f_stat"), "{:.2f}", todo="X2 joint F")
    e.num("resQinvJointDfOne", joint.get("df1"), "{:.0f}", todo="X2 joint df1")
    e.num("resQinvJointDfTwo", joint.get("df2"), "{:.0f}", todo="X2 joint df2")
    rnm = qinv.get("rnm", {}) or {}
    e.num("resQinvRnmP", rnm.get("p_value"), todo="X2 RNM-region p-value")
    e.num("resQinvRnmF", rnm.get("f_stat"), "{:.2f}", todo="X2 RNM-region F")
    e.num("resQinvRnmDfOne", rnm.get("df1"), "{:.0f}", todo="X2 RNM df1")
    e.num("resQinvRnmDfTwo", rnm.get("df2"), "{:.0f}", todo="X2 RNM df2")
    e.num("resQinvRnmRuns", rnm.get("n_runs"), "{:.0f}", todo="X2 RNM runs")
    ds = load_csv(args.inp / "dataset.csv")

    def x2_tps(q: float, n: int):
        if ds.empty:
            return None
        sel = ds[(ds["experiment"] == "X2") & (ds["n"] == n)
                 & ((ds["quota"] - q).abs() < 1e-9)]["tps"]
        return float(sel.mean()) if len(sel) else None

    e.num("resTpsQlowNfour", x2_tps(0.20, 4), "{:.1f}", todo="TPS(q=.20,n=4)")
    e.num("resTpsQmidNfour", x2_tps(0.25, 4), "{:.1f}", todo="TPS(q=.25,n=4)")
    e.num("resTpsQhighNfour", x2_tps(0.33, 4), "{:.1f}", todo="TPS(q=.33,n=4)")

    def x2_norm_ratio(n: int):
        a, b = x2_tps(0.25, n), x2_tps(0.33, n)
        return None if not a or not b else (b / 0.33) / (a / 0.25)

    for n, tag in ((4, "Four"), (7, "Seven"), (13, "Thirteen")):
        e.num(f"resQRatioN{tag}", x2_norm_ratio(n), "{:.1f}",
              todo=f"TPS/q ratio (q .33 vs .25), n={n}")
    if not ds.empty:
        x2c = ds[(ds["experiment"] == "X2") & (ds["loss_pct"] == 0)
                 & (ds["rtt_ms"] == 0)].groupby(["n", "quota"]).size()
        e.num("resXtwoRepsMin", int(x2c.min()), "{:.0f}", todo="X2 min reps")
        e.num("resXtwoRepsMax", int(x2c.max()), "{:.0f}", todo="X2 max reps")
        # runs per (n, q) cell: one "a/b/c" group per n over increasing q
        x2_q = sorted(x2c.index.get_level_values("quota").unique())
        x2_n = sorted(x2c.index.get_level_values("n").unique())
        e.raw("resXtwoCells", ", ".join(
            "/".join(str(int(x2c.get((n, q), 0))) for q in x2_q)
            for n in x2_n), todo="X2 runs per cell")
    else:
        e.num("resXtwoRepsMin", None, todo="X2 min reps")
        e.num("resXtwoRepsMax", None, todo="X2 max reps")
        e.raw("resXtwoCells", None, todo="X2 runs per cell")

    def se_at(q: str):
        for key, val in by_q.items():
            if abs(float(key) - float(q)) < 1e-9:
                return val.get("se")
        return None

    e.num("resBetaQlowSE", se_at("0.20"), "{:.2f}", todo="se beta(q=0.20)")
    e.num("resBetaQmidSE", se_at("0.25"), "{:.2f}", todo="se beta(q=0.25)")
    e.num("resBetaQhighSE", se_at("0.33"), "{:.2f}", todo="se beta(q=0.33)")
    clean_ds = ds if ds.empty else ds[(ds["loss_pct"] == 0) & (ds["rtt_ms"] == 0)]
    top = None if clean_ds.empty else clean_ds.loc[clean_ds["tps"].idxmax()]
    e.num("resTpsMaxMeasured", None if top is None else float(top["tps"]),
          "{:.0f}", todo="max TPS")
    e.num("resTpsMaxN", None if top is None else float(top["n"]), "{:.0f}",
          todo="n at max TPS")
    e.num("resTpsMaxC", None if top is None else float(top["c"]), "{:.0f}",
          todo="c at max TPS")
    e.num("resTpsMaxQ", None if top is None else float(top["quota"]), "{:.2f}",
          todo="q at max TPS")
    e.num("resKappaQuotaRatio", None if top is None
          else float(sizing.get("kappa") or 0) / float(top["quota"]), "{:.0f}",
          todo="kappa / q")

    # -- latency ---------------------------------------------------------------
    e.section("WAN degradation (X4)")
    by_rtt = fit.get("beta_by_rtt", {}) or {}
    e.num("resBetaRttZero", by_rtt.get("0"), todo="beta(0ms)")
    e.num("resBetaRttTwentyFive", by_rtt.get("25"), todo="beta(25ms)")
    e.num("resBetaRttFifty", by_rtt.get("50"), todo="beta(50ms)")
    e.num("resBetaRttHundred", by_rtt.get("100"), todo="beta(100ms)")
    e.num("resBetaRttHigh", by_rtt.get("200"), todo="beta(200ms)")
    b0, b200 = by_rtt.get("0"), by_rtt.get("200")
    d_beta = (b200 - b0) if (b0 is not None and b200 is not None) else None
    e.num("resDeltaBetaRtt", d_beta, todo="delta beta(RTT)")
    e.num("resBetaRttGap", None if b0 is None or not fit.get("se_beta")
          else abs(b0 - fit["beta"]) / fit["se_beta"], "{:.1f}",
          todo="X4 baseline vs joint fit (SE)")

    # -- detector --------------------------------------------------------------
    e.section("detector characterisation (X5): classifier flag rates")
    det = fit.get("detector", {}) or {}
    # fit.json keeps the legacy keys p_d/p_f; they are TPR/FPR of the flagging
    # classifier at one threshold, NOT per-round failure probabilities.
    e.num("resTpr", det.get("p_d"), todo="TPR")
    e.num("resFpr", det.get("p_f"), todo="FPR")
    e.num("resRho", det.get("rho"), todo="rho")
    e.num("resAuc", det.get("auc"), todo="AUC")
    ci = det.get("auc_ci95") or [None, None]
    e.num("resAucLo", ci[0], todo="AUC CI low")
    e.num("resAucHi", ci[1], todo="AUC CI high")
    e.num("resYouden", det.get("youden"), todo="Youden J")
    e.num("resDetRuns", det.get("runs"), "{:.0f}", todo="X5 runs")

    # -- coverage --------------------------------------------------------------
    e.section("prediction-interval coverage (X7)")
    cov_map = cov.get("coverage", {}) or {}
    c90 = (cov_map.get("0.9") or cov_map.get("0.90") or {}).get("delta")
    c95 = (cov_map.get("0.95") or {}).get("delta")
    e.num("resCovNinety", pct(c90), "{:.1f}\\,\\%", todo="cov90")
    e.num("resCovNinetyFive", pct(c95), "{:.1f}\\,\\%", todo="cov95")
    runs = cov.get("holdout_runs")
    e.num("resHoldoutRuns", runs, "{:.0f}", todo="holdout runs")
    e.num("resCalibRuns", cov.get("calibration_runs"), "{:.0f}",
          todo="calibration runs")
    e.num("resCalibMaxN", cov.get("calibrate_max_n"), "{:.0f}",
          todo="calibrate max n")
    e.num("resBetaCalibMaxN", (cov.get("coef") or {}).get("beta"), "{:.3f}",
          todo="beta(n<=calib max)")
    small_fit = fit.get("small_n_fit") or {}
    full_fit = fit.get("full_n_fit") or {}
    e.num("resBetaSmallN", small_fit.get("beta"), "{:.3f}", todo="beta(small n)")
    e.num("resBetaFull", full_fit.get("beta"), "{:.3f}", todo="beta(full n)")
    e.num("resBetaFullSE", full_fit.get("se_beta"), "{:.3f}",
          todo="se beta(full n)")
    e.num("resCalibNmax", fit.get("calibration_n_max"), "{:.0f}",
          todo="primary calibration n max")
    e.num("resCalibNQ", None if fit.get("calibration_n_max") is None
          else 0.25 * fit["calibration_n_max"], "{:.2f}", todo="n*q at cal. max")

    def gap_in_se(beta_other):
        if beta_other is None or not fit.get("se_beta"):
            return None
        return (beta_other - fit["beta"]) / fit["se_beta"]

    e.num("resBetaGapFull", gap_in_se(full_fit.get("beta")), "{:.1f}",
          todo="gap/SE (full-n fit)")
    e.num("resBetaGapSmallN", gap_in_se(small_fit.get("beta")), "{:.1f}",
          todo="gap/SE (small-n refit)")
    e.num("resSmallNmax", small_fit.get("n_max"), "{:.0f}", todo="small-n cut")
    local = fit.get("beta_local") or {}
    for key, name in (("4-7", "resBetaLocalA"), ("7-13", "resBetaLocalB"),
                      ("13-16", "resBetaLocalC")):
        e.num(name, local.get(key), "{:.1f}", todo=f"local beta {key}")
    e.num("resKappaSmallN", sizing.get("kappa_small_n"), "{:.1f}",
          todo="kappa(small-n fit)")
    e.num("resKappaFull", sizing.get("kappa_full_n"), "{:.1f}",
          todo="kappa(full-n fit)")
    e.num("resCovHitsNinety", None if c90 is None or runs is None
          else round(c90 * runs), "{:.0f}", todo="hits90")
    e.num("resCovHitsNinetyFive", None if c95 is None or runs is None
          else round(c95 * runs), "{:.0f}", todo="hits95")
    holdout = cov.get("holdout_n")
    # No $...$: callers wrap as $\resHoldoutN$ (and \n is a letter macro).
    e.raw("resHoldoutN",
          "n \\in \\{" + ", ".join(str(x) for x in holdout) + "\\}"
          if holdout else None,
          todo="n_holdout")

    # -- sizing ----------------------------------------------------------------
    e.section("sizing ablation (X8)")
    kappa = sizing.get("kappa")
    e.num("resKappa", kappa, "{:.1f}", todo="kappa")
    e.num("resDemand", sizing.get("demand"), "{:.0f}", todo="D_peak")
    # Scenario B/C: kappa that restores h(4) >= 0. Doubling demand doubles
    # kappa; raising beta by d_beta lowers log TPS(4) by d_beta*log 4.
    e.num("resKappaDoubled", None if kappa is None else 2.0 * kappa,
          "{:.1f}", todo="kappa(2D)")
    e.num("resKappaWan", None if kappa is None or d_beta is None
          else kappa * 4.0 ** d_beta, "{:.1f}", todo="kappa(WAN)")
    e.num("resKappaArgmaxC", sizing.get("kappa_argmax_g"), "{:.1f}",
          todo="kappa(argmax g)")
    e.num("resArgmaxC", sizing.get("concurrency_argmax_g"), "{:.0f}",
          todo="argmax g")
    e.num("resCalibCmax", sizing.get("concurrency_calib_max"), "{:.0f}",
          todo="c_cal max")
    e.raw("resKappaMode", sizing.get("kappa_mode"), todo="kappa_mode")
    e.num("resCstar", sizing.get("concurrency"), "{:.0f}", todo="c operating")
    e.num("resNminCase", sizing.get("n_min"), "{:.0f}", todo="n_min")
    _h = {int(p["n"]): p["h"] for p in sizing.get("curve", [])}
    for _n, _tag in ((4, "Four"), (5, "Five"), (6, "Six"), (7, "Seven")):
        e.num(f"resH{_tag}", _h.get(_n), "{:.2f}", todo=f"h({_n})")
    e.num("resNmaxCase", sizing.get("n_max"), "{:.0f}", todo="n_max")
    e.num("resNoptCase", sizing.get("n_opt"), "{:.0f}", todo="n*")
    e.num("resDetectorThr", (fit.get("detector") or {}).get("thr"),
          "{:.2f}", todo="detector-thr")

    def rel_cost(model: str):
        if abl.empty or "relative_cost" not in abl.columns:
            return None
        sel = abl[abl["model"] == model]["relative_cost"]
        return float(sel.iloc[0]) if len(sel) and math.isfinite(sel.iloc[0]) else None

    e.num("resCostLinear", rel_cost("linear"), "{:.2f}", todo="cost-linear")
    e.num("resCostSingle", rel_cost("single_factor"), "{:.2f}",
          todo="cost-single-factor")
    e.num("resCostUsl", rel_cost("usl"), "{:.2f}", todo="cost-usl")
    e.num("resCostOurs", rel_cost("chance_constrained"), "{:.2f}",
          todo="cost-ours")

    # -- metadata --------------------------------------------------------------
    e.section("campaign metadata")
    e.num("resNmaxMeasured", fit.get("n_max_measured"), "{:.0f}",
          todo="n_max measured")
    e.num("resTotalRuns", fit.get("total_runs"), "{:.0f}", todo="runs")
    e.num("resCoreHours", args.core_hours, "{:.1f}", todo="core-hours")

    args.out.write_text(e.render(), encoding="utf-8")
    if e.missing:
        print(f"WARNING: {len(e.missing)} value(s) still unresolved: "
              + ", ".join(e.missing))
    else:
        print(f"wrote {args.out} with all values resolved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
