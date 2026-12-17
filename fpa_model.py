import json, copy
import numpy as np
import pandas as pd


def load_config(path="config.json"):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def apply_overrides(cfg, overrides):
    """overrides = {"sales.win_rate": {"mult": 0.8}, ...}  (acepta set / mult / add)"""
    c = copy.deepcopy(cfg)
    for path, o in overrides.items():
        keys = path.split(".")
        d = c
        for k in keys[:-1]:
            d = d[k]
        k = keys[-1]
        if "set" in o: d[k] = o["set"]
        if "mult" in o: d[k] = d[k] * o["mult"]
        if "add" in o: d[k] = d[k] + o["add"]
    return c


def trend_forecast(cfg, H):
    """Benchmark estadístico: tendencia log-lineal amortiguada + estacionalidad aprendida del historial."""
    h = np.array(cfg["history"]["monthly_revenue"], float)
    n = len(h); t = np.arange(n)
    slope, inter = np.polyfit(t, np.log(h), 1)
    resid = np.log(h) - (inter + slope * t)
    m0 = pd.Period(cfg["history"]["start"], "M").month - 1
    mon = (m0 + t) % 12
    seas = np.array([resid[mon == k].mean() if (mon == k).any() else 0.0 for k in range(12)])
    seas -= seas.mean()
    phi = cfg["history"]["trend_damping"]
    last = inter + slope * (n - 1)
    f_mon = (m0 + n + np.arange(H)) % 12
    cum = np.cumsum([phi ** k for k in range(1, H + 1)]) * slope
    return np.exp(last + cum + seas[f_mon])


def headcount(cfg, dept, H):
    arr = np.full(H, float(cfg["headcount"][dept]["fte"]))
    for h in cfg["hiring_plan"]:
        if h["dept"] == dept:
            arr[h["month"] - 1:] += h["n"]
    return arr


def spread(amount, months, pre_value, H):
    """Reparte ingresos/horas de un proyecto en 'months' meses. pre_value = flujo mensual previo al periodo (rampa inicial)."""
    ext = np.concatenate([np.full(months - 1, pre_value), amount])
    out = np.convolve(ext, np.ones(months) / months)
    return out[months - 1: months - 1 + H]


def run(cfg):
    H = cfg["meta"]["horizon_months"]
    m = np.arange(H)
    idx = pd.period_range(cfg["meta"]["start"], periods=H, freq="M")
    mon = np.array([p.month - 1 for p in idx])
    s, P, D, O, O_ = cfg["sales"], cfg["products"], cfg["delivery"], cfg["opex"], cfg["opening"]
    sub, imp, con, ai = P["subscription"], P["implementation"], P["consulting"], P["ai_usage"]
    wage = (1 + O["wage_growth_annual"]) ** (m / 12)

    # 1) VENTAS: marketing -> leads -> oportunidades -> (ciclo de venta) -> cierres, limitado por capacidad comercial
    mkt = O["marketing_m1"] * (1 + O["marketing_growth"]) ** m
    leads = mkt / s["cost_per_lead"] * np.array(s["seasonality"])[mon]
    opps = leads * s["lead_to_opp"]
    cyc = int(s["sales_cycle_months"])
    opps_lag = np.concatenate([np.full(cyc, s["opening_opps_per_month"]), opps])[:H]
    deals_demand = opps_lag * s["win_rate"]
    reps = headcount(cfg, "sales", H)
    deals = np.minimum(deals_demand, reps * s["deals_per_rep_month"])
    new_subs = deals * sub["attach_rate"]
    new_impl = deals * imp["attach_rate"]

    # 2) CLIENTES (cohorte simple con churn y expansión)
    beg = np.zeros(H); end = np.zeros(H); prev = float(O_["customers"])
    for i in range(H):
        beg[i] = prev
        end[i] = prev * (1 - sub["monthly_churn"]) + new_subs[i]
        prev = end[i]
    avg = (beg + end) / 2
    mrr_pc = sub["mrr_per_customer"] * (1 + sub["monthly_expansion"]) ** m

    # 3) INGRESOS POR LÍNEA
    rev_sub = avg * mrr_pc
    dur = int(imp["duration_months"])
    pre_deals = s["opening_opps_per_month"] * s["win_rate"] * imp["attach_rate"]
    rev_imp = spread(new_impl * imp["price"], dur, pre_deals * imp["price"], H)
    hrs_imp = spread(new_impl * imp["hours_per_project"], dur, pre_deals * imp["hours_per_project"], H)
    hrs_con = avg * con["hours_per_customer_month"]
    rev_con = hrs_con * con["rate"]
    units = avg * ai["units_per_customer_month"] * (1 + ai["usage_growth_monthly"]) ** m
    rev_ai = units * ai["price_per_unit"] * (1 - ai["discount"])
    revenue = rev_sub + rev_imp + rev_con + rev_ai

    # 4) CAPACIDAD DE ENTREGA (FTE se ajustan a horas requeridas)
    hrs_req = hrs_imp + hrs_con + avg * D["support_hours_per_customer"]
    fte_need = np.ceil(hrs_req / (D["hours_per_fte_month"] * D["target_utilization"]))
    fte_del = np.maximum.accumulate(np.maximum(headcount(cfg, "delivery", H), fte_need))
    util = hrs_req / (fte_del * D["hours_per_fte_month"])

    # 5) COGS por línea
    c_host = rev_sub * sub["hosting_pct"]
    c_inf = units * ai["cost_per_unit"] * (1 - ai["unit_cost_decline_annual"]) ** (m / 12)
    c_sub = (rev_imp + rev_con) * imp["subcontract_pct"]
    c_lab = fte_del * D["cost_per_fte_month"] * wage
    cogs = c_host + c_inf + c_sub + c_lab
    gp = revenue - cogs

    # 6) OPEX
    HC = cfg["headcount"]
    pay_sales = reps * HC["sales"]["cost_per_fte_month"] * wage
    bookings = new_subs * mrr_pc * 12 + new_impl * imp["price"]
    comm = bookings * O["commission_pct"]
    pay_rd = headcount(cfg, "rd", H) * HC["rd"]["cost_per_fte_month"] * wage
    pay_ga = headcount(cfg, "ga", H) * HC["ga"]["cost_per_fte_month"] * wage
    other = O["other_m1"] * (1 + O["other_growth"]) ** m
    opex = mkt + pay_sales + comm + pay_rd + pay_ga + other
    ebitda = gp - opex

    # 7) D&A, deuda, impuestos (con pérdidas fiscales acumuladas)
    cx = np.full(H, float(cfg["capex"]["monthly"]))
    dep = O_["opening_dep_monthly"] + np.cumsum(cx) / cfg["capex"]["useful_life_months"]
    F = cfg["financing"]
    debt = np.zeros(H); interest = np.zeros(H); d = float(O_["debt"])
    for i in range(H):
        interest[i] = d * F["interest_rate_annual"] / 12
        d = max(0.0, d - F["monthly_amortization"])
        debt[i] = d
    amort = -np.diff(np.concatenate([[O_["debt"]], debt]))
    equity_in = np.zeros(H)
    for r in F["raises"]:
        equity_in[r["month"] - 1] += r["amount"]
    ebt = ebitda - dep - interest
    tax = np.zeros(H); nol = 0.0
    for i in range(H):
        if ebt[i] < 0:
            nol += -ebt[i]
        else:
            use = min(nol, ebt[i]); nol -= use
            tax[i] = (ebt[i] - use) * cfg["meta"]["tax_rate"]
    ni = ebt - tax

    # 8) CAPITAL DE TRABAJO, CAJA Y BALANCE
    W = cfg["working_capital"]
    ar = revenue * W["dso_days"] / 30
    ap = (c_host + c_inf + c_sub + mkt + other) * W["dpo_days"] / 30
    d_ar = np.diff(np.concatenate([[O_["ar"]], ar]))
    d_ap = np.diff(np.concatenate([[O_["ap"]], ap]))
    cfo = ni + dep - d_ar + d_ap
    fcf = cfo - cx
    cfin = -amort + equity_in
    net = fcf + cfin
    cash = O_["cash"] + np.cumsum(net)
    ppe = (O_["ppe_gross"] - O_["ppe_acc_dep"]) + np.cumsum(cx) - np.cumsum(dep)
    eq0 = O_["cash"] + O_["ar"] + (O_["ppe_gross"] - O_["ppe_acc_dep"]) - O_["ap"] - O_["debt"]
    equity = eq0 + np.cumsum(equity_in) + np.cumsum(ni)
    bs_check = (cash + ar + ppe) - (ap + debt + equity)

    # 9) UNIT ECONOMICS Y MÉTRICAS DE BOARD
    recur = rev_sub + rev_ai
    gm_rec = (recur - c_host - c_inf) / recur
    arpa = recur / avg
    sm = mkt + pay_sales + comm
    cac = np.where(new_subs > 0, sm / np.where(new_subs > 0, new_subs, 1), np.nan)
    ltv = arpa * gm_rec / sub["monthly_churn"] if sub["monthly_churn"] > 0 else np.full(H, np.nan)
    payback = cac / (arpa * gm_rec)
    arr = recur * 12
    burn3 = pd.Series(np.maximum(0, -fcf)).rolling(3, min_periods=1).mean().values
    nn_arr3 = pd.Series(np.diff(np.concatenate([[arr[0]], arr]))).rolling(3, min_periods=1).sum().values
    runway = np.where(burn3 > 0, cash / np.where(burn3 > 0, burn3, 1), np.inf)

    return pd.DataFrame({
        "revenue": revenue, "rev_subscription": rev_sub, "rev_implementation": rev_imp,
        "rev_consulting": rev_con, "rev_ai_usage": rev_ai, "cogs": cogs, "gross_profit": gp,
        "gross_margin": gp / revenue, "gm_recurring": gm_rec,
        "gm_services": (rev_imp + rev_con - c_lab - c_sub) / (rev_imp + rev_con),
        "gm_ai_usage": (rev_ai - c_inf) / rev_ai,
        "marketing": mkt, "sales_payroll": pay_sales, "commissions": comm, "rd_payroll": pay_rd,
        "ga_payroll": pay_ga, "other_opex": other, "opex": opex, "ebitda": ebitda,
        "depreciation": dep, "interest": interest, "tax": tax, "net_income": ni,
        "cfo": cfo, "capex": cx, "fcf": fcf, "financing": cfin, "net_cash_flow": net,
        "cash": cash, "ar": ar, "ap": ap, "debt": debt, "equity": equity, "bs_check": bs_check,
        "customers_end": end, "new_subs": new_subs, "deals": deals, "deals_demand": deals_demand,
        "sales_capped": deals_demand > reps * s["deals_per_rep_month"] + 1e-9,
        "fte_delivery": fte_del, "utilization": util, "hours_required": hrs_req,
        "arr": arr, "arpa": arpa, "cac": cac, "ltv": ltv, "ltv_cac": ltv / cac,
        "payback_months": payback, "runway_months": runway,
        "burn_multiple": np.where(nn_arr3 > 0, burn3 * 3 / np.where(nn_arr3 > 0, nn_arr3, 1), np.nan),
        "bookings": bookings, "trend_benchmark": trend_forecast(cfg, H),
    }, index=idx.astype(str))


def kpis(df, cfg):
    y1, y2 = df.iloc[:12], df.iloc[12:24]
    r = {"rev_y1": y1.revenue.sum(), "rev_y2": y2.revenue.sum()}
    r["growth_y2"] = r["rev_y2"] / r["rev_y1"] - 1
    r["gm_y2"] = y2.gross_profit.sum() / y2.revenue.sum()
    r["ebitda_y1"], r["ebitda_y2"] = y1.ebitda.sum(), y2.ebitda.sum()
    r["ebitda_margin_y2"] = r["ebitda_y2"] / r["rev_y2"]
    r["fcf_y1"], r["fcf_y2"] = y1.fcf.sum(), y2.fcf.sum()
    r["arr_end"] = df.arr.iloc[-1]
    r["rule40"] = r["growth_y2"] + r["ebitda_margin_y2"]
    r["min_cash"] = df.cash.min(); r["min_cash_month"] = df.cash.idxmin(); r["cash_end"] = df.cash.iloc[-1]
    r["funding_gap"] = max(0.0, cfg["meta"]["min_cash_buffer"] - r["min_cash"])
    r["ltv_cac"] = df.ltv_cac.iloc[-1]; r["payback"] = df.payback_months.iloc[-1]
    r["util"] = df.utilization.iloc[-1]; r["customers_end"] = df.customers_end.iloc[-1]
    r["recurring_share"] = (y2.rev_subscription.sum() + y2.rev_ai_usage.sum()) / r["rev_y2"]
    r["bs_ok"] = bool(df.bs_check.abs().max() < 0.01)
    return r