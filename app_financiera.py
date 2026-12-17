import json
import math
from copy import deepcopy
from datetime import datetime
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from fpa_model import load_config, apply_overrides, run, kpis

PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "config.json"
ARCHIVO_PLAN = PROJECT_DIR / "plan_financiero_local.json"

st.set_page_config(page_title="FP&A | Modelo financiero", page_icon="📊", layout="wide")

st.markdown(
    """
    <style>
        .block-container {padding-top: 2rem; padding-bottom: 3rem;}
        [data-testid="stMetric"] {
            background-color: rgba(128, 128, 128, 0.12);
            border: 1px solid rgba(128, 128, 128, 0.35);
            padding: 14px;
            border-radius: 10px;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

# ------------------------------------------------------------
# Utilidades
# ------------------------------------------------------------


def dinero(valor):
    if valor is None or pd.isna(valor):
        return "N/D"
    return f"${valor:,.0f}"


def porcentaje(valor):
    if valor is None or pd.isna(valor):
        return "N/D"
    return f"{valor * 100:,.1f}%"


def tabla_financiera(df, renglones):
    tabla = pd.DataFrame({e: df[c] for e, c in renglones}).T
    tabla.columns.name = "Mes"
    st.dataframe(
        tabla.style.format("{:,.0f}", na_rep="—"),
        use_container_width=True,
        height=min(700, 40 + 36 * len(tabla)),
    )


def campo_decimal(etiqueta, valor, ayuda=None):
    return st.number_input(etiqueta, value=float(valor), format="%.4f", help=ayuda)


def tomar(cfg, ruta):
    for clave in ruta:
        cfg = cfg[clave]
    return cfg


def poner(cfg, ruta, valor):
    for clave in ruta[:-1]:
        cfg = cfg[clave]
    cfg[ruta[-1]] = valor


# Drivers que se pueden mover en un forecast: (etiqueta, ruta en config, máximo)
DRIVERS = [
    ("Ingreso mensual por cliente", ("products", "subscription", "mrr_per_customer"), None),
    ("Churn mensual (0.02 = 2%)", ("products", "subscription", "monthly_churn"), 1.0),
    ("Tasa de cierre (0.20 = 20%)", ("sales", "win_rate"), 1.0),
    ("Precio por unidad de IA", ("products", "ai_usage", "price_per_unit"), None),
    ("Costo por unidad de IA", ("products", "ai_usage", "cost_per_unit"), None),
    ("Marketing del primer mes", ("opex", "marketing_m1"), None),
    ("Días de cobro", ("working_capital", "dso_days"), None),
    ("Días de pago", ("working_capital", "dpo_days"), None),
    ("CAPEX mensual", ("capex", "monthly"), None),
]

CONCEPTOS = {
    "Ingresos": "revenue",
    "Costo de ventas": "cogs",
    "Utilidad bruta": "gross_profit",
    "Gastos operativos": "opex",
    "EBITDA": "ebitda",
    "Utilidad neta": "net_income",
    "Flujo operativo": "cfo",
    "Flujo libre": "fcf",
    "Caja final": "cash",
}


def plan_vacio():
    return {"budget": None, "forecasts": {}, "reales": {}, "flujo13": None}


def leer_plan():
    if not ARCHIVO_PLAN.exists():
        return plan_vacio()
    with open(ARCHIVO_PLAN, "r", encoding="utf-8") as f:
        contenido = json.load(f)
    if not isinstance(contenido, dict):
        raise ValueError("Formato inesperado en el archivo del plan.")
    for clave, defecto in plan_vacio().items():
        contenido.setdefault(clave, defecto)
    return contenido


def guardar_plan(contenido):
    temporal = ARCHIVO_PLAN.with_suffix(".json.tmp")
    with open(temporal, "w", encoding="utf-8") as f:
        json.dump(contenido, f, ensure_ascii=False, indent=2, allow_nan=False)
    temporal.replace(ARCHIVO_PLAN)


def ahora():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def guardar_resultados(tabla):
    salida = {}
    for mes, fila in tabla.iterrows():
        valores = {}
        for columna in CONCEPTOS.values():
            v = float(fila[columna])
            valores[columna] = v if math.isfinite(v) else None
        salida[str(mes)] = valores
    return salida


def tabla_guardada(registros):
    if not registros:
        return pd.DataFrame(columns=list(CONCEPTOS.values()))
    t = pd.DataFrame.from_dict(registros, orient="index")
    t.index = t.index.astype(str)
    return t.sort_index()


# ------------------------------------------------------------
# Configuración y panel lateral
# ------------------------------------------------------------

st.title("📊 Modelo financiero dinámico")
st.caption("Prototipo local de FP&A · Los cambios de pantalla no modifican config.json.")

if not CONFIG_PATH.exists():
    st.error(f"No se encontró el archivo de configuración: {CONFIG_PATH}")
    st.stop()

try:
    config_original = load_config(str(CONFIG_PATH))
except Exception as error:
    st.error(f"No fue posible leer config.json: {error}")
    st.stop()

escenarios = list(config_original["scenarios"].keys())
if not escenarios:
    st.error("No hay escenarios definidos en config.json.")
    st.stop()

with st.sidebar:
    st.header("Panel de control")
    escenario = st.selectbox(
        "Escenario",
        options=escenarios,
        index=escenarios.index("base") if "base" in escenarios else 0,
    )

try:
    config_escenario = apply_overrides(config_original, config_original["scenarios"][escenario])
except Exception as error:
    st.error(f"No fue posible aplicar el escenario: {error}")
    st.stop()

config_modelo = deepcopy(config_escenario)

with st.sidebar:
    st.caption(
        "Los valores iniciales son los del escenario. "
        "Los porcentajes van como decimal: 0.05 = 5%."
    )
    with st.form(key=f"supuestos_{escenario}"):
        st.subheader("Drivers")
        valores_driver = {}
        for etiqueta, ruta, maximo in DRIVERS:
            valores_driver[ruta] = campo_decimal(etiqueta, tomar(config_escenario, ruta))
        st.form_submit_button("Actualizar modelo", type="primary")

errores = []
for etiqueta, ruta, maximo in DRIVERS:
    valor = valores_driver[ruta]
    if valor < 0:
        errores.append(f"'{etiqueta}' no puede ser negativo.")
    if maximo is not None and valor > maximo:
        errores.append(f"'{etiqueta}' no puede ser mayor a {maximo}.")
    poner(config_modelo, ruta, valor)

if errores:
    for e in errores:
        st.error(e)
    st.stop()

try:
    df = run(config_modelo)
    indicadores = kpis(df, config_modelo)
except Exception as error:
    st.error(f"No fue posible calcular el modelo: {error}")
    st.stop()

try:
    plan = leer_plan()
except Exception as error:
    st.error(
        "No se pudo leer plan_financiero_local.json. "
        f"No se sobrescribió el archivo. Detalle: {error}"
    )
    st.stop()

st.caption(f"Escenario: {escenario} · Periodo: {df.index[0]} a {df.index[-1]}")

(
    t_resumen, t_resultados, t_caja, t_balance, t_drivers,
    t_dashboard, t_budget, t_13, t_escenarios,
) = st.tabs(
    [
        "Resumen ejecutivo", "Estado de resultados", "Flujo de efectivo",
        "Balance", "Clientes y capacidad", "Dashboard",
        "Budget y forecast", "Flujo 13 semanas", "Escenarios",
    ]
)

# ------------------------------------------------------------
# 1. Resumen ejecutivo
# ------------------------------------------------------------
with t_resumen:
    st.subheader("Indicadores ejecutivos")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Ingresos año 2", dinero(indicadores["rev_y2"]))
    c2.metric("Margen bruto año 2", porcentaje(indicadores["gm_y2"]))
    c3.metric("EBITDA año 2", dinero(indicadores["ebitda_y2"]))
    c4.metric("Caja mínima", dinero(indicadores["min_cash"]))

    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Caja final", dinero(indicadores["cash_end"]))
    c6.metric("Fondeo requerido", dinero(indicadores["funding_gap"]))
    c7.metric("ARR final", dinero(indicadores["arr_end"]))
    c8.metric("Clientes finales", f"{indicadores['customers_end']:,.1f}")

    st.subheader("Ingresos y EBITDA")
    g = go.Figure()
    g.add_bar(x=df.index, y=df["revenue"], name="Ingresos", marker_color="#2563eb")
    g.add_scatter(x=df.index, y=df["ebitda"], name="EBITDA", mode="lines+markers",
                  line=dict(color="#f59e0b", width=3))
    g.update_layout(template="plotly_white", hovermode="x unified",
                    legend=dict(orientation="h"), yaxis_title="Importe")
    st.plotly_chart(g, use_container_width=True)

    if indicadores["bs_ok"]:
        st.success("El balance calculado cuadra según la validación del motor.")
    else:
        st.error("El balance calculado no cuadra. Revisa el motor y los supuestos.")

# ------------------------------------------------------------
# 2. Estado de resultados
# ------------------------------------------------------------
with t_resultados:
    st.subheader("Estado de resultados mensual")
    tabla_financiera(df, [
        ("Ingresos por suscripción", "rev_subscription"),
        ("Ingresos por implementación", "rev_implementation"),
        ("Ingresos por consultoría", "rev_consulting"),
        ("Ingresos por consumo de IA", "rev_ai_usage"),
        ("INGRESOS TOTALES", "revenue"),
        ("Costo de ventas", "cogs"),
        ("UTILIDAD BRUTA", "gross_profit"),
        ("Marketing", "marketing"),
        ("Nómina comercial", "sales_payroll"),
        ("Comisiones", "commissions"),
        ("Nómina de desarrollo", "rd_payroll"),
        ("Nómina administrativa", "ga_payroll"),
        ("Otros gastos", "other_opex"),
        ("GASTOS OPERATIVOS TOTALES", "opex"),
        ("EBITDA", "ebitda"),
        ("Depreciación", "depreciation"),
        ("Intereses", "interest"),
        ("Impuestos", "tax"),
        ("UTILIDAD NETA", "net_income"),
    ])

# ------------------------------------------------------------
# 3. Flujo de efectivo
# ------------------------------------------------------------
with t_caja:
    st.subheader("Flujo de efectivo mensual")
    g = go.Figure()
    g.add_scatter(x=df.index, y=df["cash"], name="Caja final", mode="lines+markers",
                  line=dict(color="#10b981", width=3))
    g.update_layout(template="plotly_white", hovermode="x unified", yaxis_title="Caja")
    st.plotly_chart(g, use_container_width=True)
    tabla_financiera(df, [
        ("Flujo operativo", "cfo"),
        ("CAPEX", "capex"),
        ("Flujo libre", "fcf"),
        ("Flujo de financiamiento", "financing"),
        ("FLUJO NETO", "net_cash_flow"),
        ("CAJA FINAL", "cash"),
    ])

# ------------------------------------------------------------
# 4. Balance
# ------------------------------------------------------------
with t_balance:
    st.subheader("Balance: cuentas disponibles en el motor")
    tabla_financiera(df, [
        ("Efectivo", "cash"),
        ("Cuentas por cobrar", "ar"),
        ("Cuentas por pagar", "ap"),
        ("Deuda", "debt"),
        ("Capital contable", "equity"),
        ("Diferencia de balance", "bs_check"),
    ])
    st.caption("Muestra las cuentas que el motor entrega; no es un balance completo.")

# ------------------------------------------------------------
# 5. Clientes y capacidad
# ------------------------------------------------------------
with t_drivers:
    st.subheader("Clientes, ventas y capacidad")
    tabla_financiera(df, [
        ("Clientes nuevos", "new_subs"),
        ("Clientes finales", "customers_end"),
        ("Demanda de cierres", "deals_demand"),
        ("Cierres realizados", "deals"),
        ("Horas requeridas", "hours_required"),
        ("Personal de entrega (FTE)", "fte_delivery"),
        ("Ingresos contratados (bookings)", "bookings"),
    ])
    st.caption("El motor usa promedios, por eso puede mostrar valores fraccionarios.")

# ------------------------------------------------------------
# 6. Dashboard
# ------------------------------------------------------------
with t_dashboard:
    st.subheader("Dashboard para CEO / CFO / Board")

    d1, d2, d3, d4 = st.columns(4)
    d1.metric("Ingresos año 2", dinero(indicadores["rev_y2"]))
    d2.metric("EBITDA año 2", dinero(indicadores["ebitda_y2"]))
    d3.metric("Caja mínima", dinero(indicadores["min_cash"]))
    d4.metric("Fondeo requerido", dinero(indicadores["funding_gap"]))

    if indicadores["funding_gap"] and indicadores["funding_gap"] > 0:
        st.warning(
            f"El modelo requiere fondeo de {dinero(indicadores['funding_gap'])} "
            "con estos supuestos."
        )
    else:
        st.success("El modelo no muestra necesidad de fondeo con estos supuestos.")

    fila1_a, fila1_b = st.columns(2)

    with fila1_a:
        g = go.Figure()
        for nombre, col in [
            ("Suscripción", "rev_subscription"),
            ("Implementación", "rev_implementation"),
            ("Consultoría", "rev_consulting"),
            ("Consumo de IA", "rev_ai_usage"),
        ]:
            g.add_bar(x=df.index, y=df[col], name=nombre)
        g.update_layout(barmode="stack", title="Mezcla de ingresos",
                        template="plotly_white", hovermode="x unified",
                        legend=dict(orientation="h"))
        st.plotly_chart(g, use_container_width=True)

    with fila1_b:
        margen_bruto = (df["gross_profit"] / df["revenue"]).where(df["revenue"] != 0)
        margen_ebitda = (df["ebitda"] / df["revenue"]).where(df["revenue"] != 0)
        g = go.Figure()
        g.add_scatter(x=df.index, y=margen_bruto * 100, name="Margen bruto %", mode="lines")
        g.add_scatter(x=df.index, y=margen_ebitda * 100, name="Margen EBITDA %", mode="lines")
        g.update_layout(title="Márgenes (%)", template="plotly_white",
                        hovermode="x unified", legend=dict(orientation="h"))
        st.plotly_chart(g, use_container_width=True)

    fila2_a, fila2_b = st.columns(2)

    with fila2_a:
        g = go.Figure()
        g.add_scatter(x=df.index, y=df["cash"], name="Caja final", mode="lines+markers",
                      line=dict(color="#10b981", width=3))
        g.add_hline(y=0, line_dash="dash", line_color="#dc2626")
        g.update_layout(title="Caja final (línea roja = cero)",
                        template="plotly_white", hovermode="x unified")
        st.plotly_chart(g, use_container_width=True)

    with fila2_b:
        g = go.Figure()
        g.add_bar(x=df.index, y=df["customers_end"], name="Clientes finales",
                  marker_color="#6366f1")
        g.add_scatter(x=df.index, y=df["new_subs"], name="Clientes nuevos",
                      mode="lines+markers", line=dict(color="#f59e0b"))
        g.update_layout(title="Clientes", template="plotly_white",
                        hovermode="x unified", legend=dict(orientation="h"))
        st.plotly_chart(g, use_container_width=True)

# ------------------------------------------------------------
# 7. Budget y forecast
# ------------------------------------------------------------
with t_budget:
    st.subheader("Budget, forecast y resultados reales")
    st.caption(
        "El budget cerrado, los forecasts y los reales se guardan en "
        "plan_financiero_local.json, junto a esta aplicación."
    )

    # ---- 1. Budget ----
    st.markdown("#### 1. Budget")

    if plan["budget"] is None:
        st.info(
            "Estado: BORRADOR. Ajusta los drivers del panel izquierdo "
            "(botón 'Actualizar modelo') y, cuando estés conforme, ciérralo."
        )
        vista = df[["revenue", "gross_profit", "opex", "ebitda", "cash"]].T
        vista.index = ["Ingresos", "Utilidad bruta", "Gastos operativos", "EBITDA", "Caja final"]
        st.dataframe(vista.style.format("{:,.0f}", na_rep="—"), use_container_width=True)

        ok = st.checkbox("Revisé los supuestos y apruebo cerrar este budget.")
        if st.button("Cerrar budget", disabled=not ok, type="primary"):
            try:
                actual = leer_plan()
                if actual["budget"] is not None:
                    st.error("Ya existe un budget cerrado. No se reemplazó.")
                else:
                    actual["budget"] = {
                        "estado": "CERRADO",
                        "fecha_cierre": ahora(),
                        "escenario": escenario,
                        "configuracion": deepcopy(config_modelo),
                        "resultados": guardar_resultados(df),
                    }
                    guardar_plan(actual)
                    st.rerun()
            except Exception as error:
                st.error(f"No se pudo cerrar el budget: {error}")
    else:
        b = plan["budget"]
        tabla_budget = tabla_guardada(b["resultados"])
        st.success(
            f"Estado: CERRADO · Escenario: {b['escenario']} · Cierre: {b['fecha_cierre']}"
        )
        st.caption(
            "Mover drivers o crear forecasts no modifica este budget. "
            "La aplicación no tiene botón para sobrescribirlo."
        )
        with st.expander("Ver budget cerrado"):
            cols = list(CONCEPTOS.values())
            vista = tabla_budget[cols].T
            vista.index = list(CONCEPTOS.keys())
            st.dataframe(vista.style.format("{:,.0f}", na_rep="—"), use_container_width=True)

        # ---- 2. Forecast ----
        st.markdown("#### 2. Crear forecast")
        st.caption("Los valores iniciales son los drivers actuales del panel izquierdo.")

        with st.form("form_forecast"):
            nombre_fc = st.text_input("Nombre del forecast", placeholder="Ej.: Forecast Q1")
            columnas = st.columns(3)
            valores_fc = {}
            for i, (etiqueta, ruta, maximo) in enumerate(DRIVERS):
                with columnas[i % 3]:
                    valores_fc[ruta] = st.number_input(
                        etiqueta,
                        min_value=0.0,
                        max_value=maximo,
                        value=float(tomar(config_modelo, ruta)),
                        format="%.4f",
                        key=f"fc_{'_'.join(ruta)}",
                    )
            crear = st.form_submit_button("Crear y guardar forecast", type="primary")

        if crear:
            nombre = nombre_fc.strip()
            if not nombre:
                st.error("Escribe un nombre para el forecast.")
            else:
                try:
                    actual = leer_plan()
                    if nombre in actual["forecasts"]:
                        st.error("Ya existe un forecast con ese nombre. Usa otro.")
                    else:
                        cfg_fc = deepcopy(config_modelo)
                        for ruta, valor in valores_fc.items():
                            poner(cfg_fc, ruta, valor)
                        df_fc = run(cfg_fc)
                        actual["forecasts"][nombre] = {
                            "fecha_creacion": ahora(),
                            "escenario_base": escenario,
                            "configuracion": cfg_fc,
                            "resultados": guardar_resultados(df_fc),
                        }
                        guardar_plan(actual)
                        st.rerun()
                except Exception as error:
                    st.error(f"No se pudo crear el forecast: {error}")

        # ---- 3. Reales ----
        st.markdown("#### 3. Capturar resultados reales")
        st.caption("Deja en blanco lo que no conozcas. Costos y gastos, en positivo.")

        meses = list(tabla_budget.index)
        mes_real = st.selectbox("Mes", options=meses)
        guardado = plan["reales"].get(mes_real, {})
        base = pd.DataFrame({
            "Concepto": list(CONCEPTOS.keys()),
            "Real": [guardado.get(c) for c in CONCEPTOS.values()],
        })
        base["Real"] = pd.to_numeric(base["Real"], errors="coerce")

        editado = st.data_editor(
            base,
            key=f"editor_real_{mes_real}",
            hide_index=True,
            use_container_width=True,
            disabled=["Concepto"],
            column_config={"Real": st.column_config.NumberColumn("Real", format="%.2f")},
        )

        if st.button("Guardar reales del mes"):
            try:
                actual = leer_plan()
                actual["reales"][mes_real] = {
                    clave: (float(v) if pd.notna(v) and math.isfinite(float(v)) else None)
                    for clave, v in zip(CONCEPTOS.values(), editado["Real"])
                }
                guardar_plan(actual)
                st.success(f"Reales de {mes_real} guardados.")
                st.rerun()
            except Exception as error:
                st.error(f"No se pudieron guardar los reales: {error}")

        # ---- 4. Comparación ----
        st.markdown("#### 4. Real vs. Budget vs. Forecast")

        opciones = ["(sin forecast)"] + list(plan["forecasts"].keys())
        fc_elegido = st.selectbox("Forecast a comparar", options=opciones)
        concepto = st.selectbox("Concepto", options=list(CONCEPTOS.keys()), key="concepto_cmp")
        clave = CONCEPTOS[concepto]

        t_real = tabla_guardada(plan["reales"])
        comp = pd.DataFrame(index=tabla_budget.index)
        comp["Budget"] = tabla_budget[clave]

        if fc_elegido != "(sin forecast)":
            t_fc = tabla_guardada(plan["forecasts"][fc_elegido]["resultados"])
            comp["Forecast"] = t_fc[clave].reindex(comp.index)
        else:
            comp["Forecast"] = float("nan")

        comp["Real"] = (
            t_real[clave].reindex(comp.index)
            if clave in t_real.columns else float("nan")
        )
        comp["Real vs Budget"] = comp["Real"] - comp["Budget"]
        comp["Forecast vs Budget"] = comp["Forecast"] - comp["Budget"]
        comp["Real vs Forecast"] = comp["Real"] - comp["Forecast"]

        st.caption(
            "Las variaciones son restas directas; el signo no indica si es favorable. "
            "Los meses sin dato aparecen como —."
        )
        st.dataframe(
            comp.astype(float).T.style.format("{:,.0f}", na_rep="—"),
            use_container_width=True,
        )

        g = go.Figure()
        for serie in ["Budget", "Forecast", "Real"]:
            g.add_scatter(x=comp.index, y=comp[serie], name=serie,
                          mode="lines+markers", connectgaps=False)
        g.update_layout(title=f"{concepto}: Real vs. Budget vs. Forecast",
                        template="plotly_white", hovermode="x unified",
                        legend=dict(orientation="h"))
        st.plotly_chart(g, use_container_width=True)

        st.caption(
            "Los forecasts se calculan con el motor mensual. Los reales se comparan "
            "pero todavía no recalculan los meses futuros."
        )

# ------------------------------------------------------------
# 8. Flujo de 13 semanas (captura manual)
# ------------------------------------------------------------
with t_13:
    st.subheader("Flujo de caja de 13 semanas")
    st.caption(
        "Captura manual. Todavía NO está conectado al motor mensual: "
        "los importes los escribes tú."
    )

    caja_inicial = st.number_input(
        "Caja inicial", value=float((plan["flujo13"] or {}).get("caja_inicial", 0.0)),
        format="%.2f",
    )

    columnas_13 = ["Cobros", "Nómina", "Proveedores", "Otros pagos", "Financiamiento"]
    if plan["flujo13"] and plan["flujo13"].get("tabla"):
        base13 = pd.DataFrame(plan["flujo13"]["tabla"])
    else:
        base13 = pd.DataFrame({c: [0.0] * 13 for c in columnas_13})
    base13.insert(0, "Semana", [f"S{i}" for i in range(1, 14)])

    ed13 = st.data_editor(
        base13, hide_index=True, use_container_width=True,
        disabled=["Semana"], key="editor_13",
    )

    calc = ed13.copy()
    for c in columnas_13:
        calc[c] = pd.to_numeric(calc[c], errors="coerce").fillna(0.0)
    calc["Flujo neto"] = (
        calc["Cobros"] + calc["Financiamiento"]
        - calc["Nómina"] - calc["Proveedores"] - calc["Otros pagos"]
    )
    calc["Caja final"] = caja_inicial + calc["Flujo neto"].cumsum()

    st.dataframe(
        calc[["Semana", "Flujo neto", "Caja final"]].set_index("Semana").T
        .style.format("{:,.0f}"),
        use_container_width=True,
    )

    g = go.Figure()
    g.add_scatter(x=calc["Semana"], y=calc["Caja final"], mode="lines+markers",
                  name="Caja final", line=dict(color="#10b981", width=3))
    g.add_hline(y=0, line_dash="dash", line_color="#dc2626")
    g.update_layout(template="plotly_white", hovermode="x unified")
    st.plotly_chart(g, use_container_width=True)

    if (calc["Caja final"] < 0).any():
        st.error("Hay semanas con caja negativa.")

    if st.button("Guardar flujo de 13 semanas"):
        try:
            actual = leer_plan()
            actual["flujo13"] = {
                "caja_inicial": float(caja_inicial),
                "tabla": {c: [float(x) for x in calc[c]] for c in columnas_13},
                "guardado": ahora(),
            }
            guardar_plan(actual)
            st.success("Flujo de 13 semanas guardado.")
        except Exception as error:
            st.error(f"No se pudo guardar: {error}")

# ------------------------------------------------------------
# 9. Escenarios
# ------------------------------------------------------------
with t_escenarios:
    st.subheader("Comparación de escenarios")
    st.caption(
        "Cada escenario se calcula con los valores de config.json, "
        "sin los cambios del panel izquierdo."
    )

    filas = []
    caja_por_escenario = {}

    for nombre in escenarios:
        try:
            cfg = apply_overrides(config_original, config_original["scenarios"][nombre])
            d = run(cfg)
            k = kpis(d, cfg)
            caja_por_escenario[nombre] = d["cash"]
            filas.append({
                "Escenario": nombre,
                "Ingresos año 2": k["rev_y2"],
                "Margen bruto año 2": k["gm_y2"],
                "EBITDA año 2": k["ebitda_y2"],
                "Caja mínima": k["min_cash"],
                "Caja final": k["cash_end"],
                "Fondeo requerido": k["funding_gap"],
                "ARR final": k["arr_end"],
                "Clientes finales": k["customers_end"],
            })
        except Exception as error:
            st.warning(f"No se pudo calcular el escenario '{nombre}': {error}")

    if filas:
        tabla_esc = pd.DataFrame(filas).set_index("Escenario")
        formato = {c: "{:,.0f}" for c in tabla_esc.columns}
        formato["Margen bruto año 2"] = "{:.1%}"
        st.dataframe(tabla_esc.style.format(formato, na_rep="—"), use_container_width=True)

        g = go.Figure()
        for nombre, serie in caja_por_escenario.items():
            g.add_scatter(x=serie.index, y=serie, name=nombre, mode="lines")
        g.add_hline(y=0, line_dash="dash", line_color="#dc2626")
        g.update_layout(title="Caja final por escenario", template="plotly_white",
                        hovermode="x unified", legend=dict(orientation="h"))
        st.plotly_chart(g, use_container_width=True)