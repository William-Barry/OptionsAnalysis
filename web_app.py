"""PyScript frontend for OptionsAnalysis running entirely in the browser."""

import asyncio
import bisect
import csv
import html
import io
import math
from datetime import date
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from pyscript import document, fetch, when, window
from pyscript.ffi import create_proxy, to_js

from options_analysis import (
    AnalysisSummary,
    ContractData,
    IndexData,
    parse_index_csv,
    run_monthly_analysis,
)

DEFAULTS = ContractData()

loaded_index_data: List[IndexData] = []
loaded_source_name: str = ""
last_summary: Optional[AnalysisSummary] = None
last_yearly_chart_rows: List[Dict[str, Any]] = []

sort_state = {
    "fails": {"key": "fail_date", "dir": "asc"},
    "yearly": {"key": "year", "dir": "asc"},
}

chart_state: Dict[str, Dict[str, Any]] = {
    "yearly_bar": {"rows": [], "hover_idx": -1, "geom": None},
    "cumulative": {"rows": [], "hover_idx": -1, "geom": None},
    "price_series": {"index_data": [], "fail_pts": [], "hover_pt": None, "geom": None},
}

_resize_timer_id: Optional[int] = None


def _el(element_id: str):
    return document.getElementById(element_id)


# --- Formatting helpers ---
def format_currency(val: float) -> str:
    formatted = f"{abs(val):,.2f}"
    return f"-${formatted}" if val < 0 else f"${formatted}"


def format_number(val: float) -> str:
    return f"{val:,.2f}"


def format_compact_currency(val: float) -> str:
    abs_val = abs(val)
    sign = "-" if val < 0 else ""
    if abs_val >= 1e6:
        return f"{sign}${abs_val / 1e6:.1f}M"
    if abs_val >= 1e3:
        decimals = 0 if abs_val >= 1e4 else 1
        return f"{sign}${abs_val / 1e3:.{decimals}f}k"
    return f"{sign}${abs_val:.0f}"


def show_banner(element_id: str, msg: str, kind: str) -> None:
    el = _el(element_id)
    el.textContent = msg
    el.className = f"banner banner-{kind}"


def hide_banner(element_id: str) -> None:
    el = _el(element_id)
    el.className = "banner hidden"
    el.textContent = ""


# --- Dataset loading ---
def load_csv_text(text: str, source_name: str) -> None:
    global loaded_index_data, loaded_source_name
    try:
        parsed = parse_index_csv(text)
        if len(parsed) < 2:
            show_banner(
                "dataBanner",
                f'File "{source_name}" does not contain enough OHLC rows.',
                "warn",
            )
            return
        loaded_index_data = parsed
        loaded_source_name = source_name
        hide_banner("dataBanner")
        status_el = _el("datasetStatus")
        status_el.textContent = (
            f"{source_name} \u00b7 {len(parsed):,} bars \u00b7 "
            f"{parsed[0].date.isoformat()} to {parsed[-1].date.isoformat()}"
        )
        status_el.classList.add("loaded")
    except Exception as exc:
        show_banner("dataBanner", f'Could not parse "{source_name}": {exc}', "error")


async def _read_browser_file(file_obj) -> None:
    if not file_obj:
        return
    try:
        text = await file_obj.text()
        load_csv_text(str(text), str(file_obj.name))
    except Exception as exc:
        show_banner("dataBanner", f'Failed to read "{file_obj.name}": {exc}', "error")


async def load_preset_dataset(path: str) -> None:
    if not path:
        show_banner("dataBanner", "Select a bundled dataset from the dropdown first.", "warn")
        return
    try:
        response = await fetch(quote(path, safe="/"))
        if not response.ok:
            raise RuntimeError(f"HTTP {response.status}")
        text = await response.text()
        load_csv_text(str(text), path)
    except Exception as exc:
        show_banner(
            "dataBanner",
            f'Could not fetch "{path}" ({exc}). Ensure the site is served over HTTP(S) or upload a CSV file above.',
            "warn",
        )


@when("click", "#dropZone")
def on_drop_zone_click(event) -> None:
    _el("csvFileInput").click()


@when("keydown", "#dropZone")
def on_drop_zone_keydown(event) -> None:
    if event.key in ("Enter", " "):
        event.preventDefault()
        _el("csvFileInput").click()


@when("change", "#csvFileInput")
async def on_file_change(event) -> None:
    files = event.target.files
    if files and files.length > 0:
        await _read_browser_file(files.item(0))
        event.target.value = ""


@when("dragenter", "#dropZone")
def on_drag_enter(event) -> None:
    event.preventDefault()
    _el("dropZone").classList.add("drag-over")


@when("dragover", "#dropZone")
def on_drag_over(event) -> None:
    event.preventDefault()
    _el("dropZone").classList.add("drag-over")


@when("dragleave", "#dropZone")
def on_drag_leave(event) -> None:
    event.preventDefault()
    _el("dropZone").classList.remove("drag-over")


@when("drop", "#dropZone")
async def on_drop(event) -> None:
    event.preventDefault()
    _el("dropZone").classList.remove("drag-over")
    dt = event.dataTransfer
    if dt and dt.files and dt.files.length > 0:
        await _read_browser_file(dt.files.item(0))


@when("click", "#loadPresetBtn")
async def on_load_preset_click(event) -> None:
    await load_preset_dataset(str(_el("presetSelect").value))


@when("change", "#presetSelect")
async def on_preset_change(event) -> None:
    val = str(_el("presetSelect").value)
    if val:
        await load_preset_dataset(val)


# --- Form parameter helpers ---
def sync_max_contracts_min() -> None:
    raw = str(_el("startingContracts").value).strip()
    if not raw:
        return
    try:
        contracts = float(raw)
    except ValueError:
        return
    max_el = _el("maxContractsPerMonth")
    max_el.min = str(max(0.0, contracts))
    try:
        max_val = float(str(max_el.value).strip())
    except ValueError:
        max_val = math.nan
    if math.isnan(max_val) or max_val < contracts:
        max_el.value = str(int(contracts) if contracts.is_integer() else contracts)


@when("input", "#startingContracts")
def on_starting_contracts_input(event) -> None:
    sync_max_contracts_min()


@when("change", "#compoundGains")
def on_compound_gains_change(event) -> None:
    _el("maxContractsPerMonth").disabled = not bool(_el("compoundGains").checked)


@when("click", "#resetDefaultsBtn")
def on_reset_defaults(event) -> None:
    default_max = max(50.0, DEFAULTS.contracts) if DEFAULTS.max_contracts_per_month is None else max(DEFAULTS.max_contracts_per_month, DEFAULTS.contracts)
    _el("startingContracts").value = str(int(DEFAULTS.contracts) if DEFAULTS.contracts.is_integer() else DEFAULTS.contracts)
    _el("monthlyDelta").value = f"{DEFAULTS.monthly_delta * 100.0:.2f}"
    _el("maxContractsPerMonth").value = str(int(default_max) if default_max.is_integer() else default_max)
    _el("contractCredit").value = f"{DEFAULTS.credit:.4f}"
    _el("minFailDelta").value = f"{DEFAULTS.min_fail_delta * 100.0:.2f}"
    _el("failPercentLoss").value = f"{DEFAULTS.fail_percent_loss:.4f}"
    _el("contractCost").value = str(int(DEFAULTS.contract_cost) if DEFAULTS.contract_cost.is_integer() else DEFAULTS.contract_cost)
    _el("maxFailDelta").value = f"{DEFAULTS.max_fail_delta * 100.0:.2f}"
    _el("startingEquity").value = str(int(DEFAULTS.starting_equity) if DEFAULTS.starting_equity.is_integer() else DEFAULTS.starting_equity)
    _el("compoundGains").checked = DEFAULTS.compound_gains
    _el("maxContractsPerMonth").disabled = not DEFAULTS.compound_gains
    sync_max_contracts_min()
    hide_banner("validationBanner")


def _parse_float_field(element_id: str) -> float:
    raw = str(_el(element_id).value).strip()
    if not raw:
        raise ValueError("All strategy parameter fields must contain valid numbers.")
    val = float(raw)
    if math.isnan(val) or math.isinf(val):
        raise ValueError("All strategy parameter fields must contain valid numbers.")
    return val


def read_config() -> ContractData:
    contracts = _parse_float_field("startingContracts")
    monthly_delta_pct = _parse_float_field("monthlyDelta")
    max_contracts_per_month = _parse_float_field("maxContractsPerMonth")
    credit = _parse_float_field("contractCredit")
    min_fail_delta_pct = _parse_float_field("minFailDelta")
    fail_percent_loss = _parse_float_field("failPercentLoss")
    contract_cost = _parse_float_field("contractCost")
    max_fail_delta_pct = _parse_float_field("maxFailDelta")
    starting_equity = _parse_float_field("startingEquity")
    compound_gains = bool(_el("compoundGains").checked)

    if contracts < 0:
        raise ValueError("Starting Contracts cannot be negative.")

    return ContractData(
        starting_equity=starting_equity,
        credit=credit,
        contracts=contracts,
        monthly_delta=monthly_delta_pct / 100.0,
        contract_cost=contract_cost,
        max_fail_delta=max_fail_delta_pct / 100.0,
        min_fail_delta=min_fail_delta_pct / 100.0,
        fail_percent_loss=fail_percent_loss,
        compound_gains=compound_gains,
        max_contracts_per_month=max(max_contracts_per_month, contracts),
    )


# --- Interactive Canvas Charts ---
def _get_theme_colors() -> Dict[str, str]:
    cs = window.getComputedStyle(document.documentElement)
    return {
        "blue": str(cs.getPropertyValue("--chart-blue")).strip(),
        "gain": str(cs.getPropertyValue("--chart-gain")).strip(),
        "loss": str(cs.getPropertyValue("--chart-loss")).strip(),
        "grid": str(cs.getPropertyValue("--chart-grid")).strip(),
        "axis": str(cs.getPropertyValue("--chart-axis")).strip(),
        "text": str(cs.getPropertyValue("--text")).strip(),
        "surface": str(cs.getPropertyValue("--surface")).strip(),
    }


def _setup_hidpi_canvas(canvas):
    rect = canvas.parentElement.getBoundingClientRect()
    dpr = float(window.devicePixelRatio or 1.0)
    width = max(260, int(rect.width))
    height = max(200, int(rect.height))
    canvas.width = int(width * dpr)
    canvas.height = int(height * dpr)
    ctx = canvas.getContext("2d")
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    return ctx, width, height


def _nice_ticks(min_val: float, max_val: float, target_count: int = 6):
    if min_val == max_val:
        pad = abs(min_val) * 0.1 or 1.0
        min_val -= pad
        max_val += pad
    span = max_val - min_val
    raw_step = span / max(1, target_count - 1)
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.5:
        step = 1.0 * mag
    elif norm <= 3.0:
        step = 2.0 * mag
    elif norm <= 7.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag

    nice_min = math.floor(min_val / step) * step
    nice_max = math.ceil(max_val / step) * step
    ticks: List[float] = []
    v = nice_min
    while v <= nice_max + step * 0.001:
        ticks.append(v)
        v += step
    return ticks, nice_min, nice_max


def _position_tooltip(client_x: float, client_y: float, html_content: str) -> None:
    tooltip = _el("chartTooltip")
    tooltip.innerHTML = html_content
    tooltip.classList.remove("hidden")
    tt_rect = tooltip.getBoundingClientRect()
    left = client_x + 14
    top = client_y - tt_rect.height - 10
    if left + tt_rect.width > window.innerWidth - 10:
        left = client_x - tt_rect.width - 14
    if top < 10:
        top = client_y + 14
    tooltip.style.left = f"{left}px"
    tooltip.style.top = f"{top}px"


def _hide_tooltip() -> None:
    _el("chartTooltip").classList.add("hidden")


def _render_yearly_bar_chart() -> None:
    state = chart_state["yearly_bar"]
    rows = state["rows"]
    hover_idx = state["hover_idx"]
    canvas = _el("yearlyBarCanvas")
    colors = _get_theme_colors()
    ctx, width, height = _setup_hidpi_canvas(canvas)

    pad = {"top": 18, "right": 16, "bottom": 38, "left": 68}
    plot_w = width - pad["left"] - pad["right"]
    plot_h = height - pad["top"] - pad["bottom"]

    vals = [r["win_loss"] for r in rows]
    raw_min = min([0.0] + vals)
    raw_max = max([0.0] + vals)
    ticks, t_min, t_max = _nice_ticks(raw_min, raw_max, 6)
    y_denom = (t_max - t_min) or 1.0

    def y_scale(v: float) -> float:
        return pad["top"] + ((t_max - v) / y_denom) * plot_h

    state["geom"] = {"pad": pad, "width": width, "height": height, "plot_w": plot_w}

    ctx.clearRect(0, 0, width, height)
    ctx.font = "11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"

    for t in ticks:
        y = y_scale(t)
        is_zero = abs(t) < 1e-9
        ctx.strokeStyle = colors["axis"] if is_zero else colors["grid"]
        ctx.lineWidth = 1.2 if is_zero else 1.0
        ctx.beginPath()
        ctx.moveTo(pad["left"], y)
        ctx.lineTo(width - pad["right"], y)
        ctx.stroke()

        ctx.fillStyle = colors["axis"]
        ctx.textAlign = "right"
        ctx.textBaseline = "middle"
        ctx.fillText(format_compact_currency(t), pad["left"] - 8, y)

    n = len(rows)
    if n == 0:
        return

    slot_w = plot_w / n
    bar_w = max(6.0, min(48.0, slot_w * 0.68))
    zero_y = y_scale(0.0)
    step = max(1, math.ceil(n / 12))

    for idx, row in enumerate(rows):
        cx = pad["left"] + idx * slot_w + slot_w / 2.0
        x = cx - bar_w / 2.0
        y_val = y_scale(row["win_loss"])
        top = min(y_val, zero_y)
        bar_h = max(1.0, abs(zero_y - y_val))

        ctx.fillStyle = colors["gain"] if row["win_loss"] >= 0 else colors["loss"]
        ctx.globalAlpha = 0.92 if (hover_idx == -1 or hover_idx == idx) else 0.45
        ctx.fillRect(x, top, bar_w, bar_h)
        ctx.globalAlpha = 1.0

        if idx % step == 0 or idx == n - 1:
            ctx.fillStyle = colors["axis"]
            ctx.textAlign = "center"
            ctx.textBaseline = "top"
            ctx.fillText(row["year"], cx, height - pad["bottom"] + 10)


@when("mousemove", "#yearlyBarCanvas")
def on_yearly_bar_move(event) -> None:
    state = chart_state["yearly_bar"]
    rows = state["rows"]
    geom = state["geom"]
    if not rows or not geom:
        return
    rect = _el("yearlyBarCanvas").getBoundingClientRect()
    mx = event.clientX - rect.left
    my = event.clientY - rect.top
    pad = geom["pad"]
    if (
        mx < pad["left"]
        or mx > geom["width"] - pad["right"]
        or my < pad["top"]
        or my > geom["height"] - pad["bottom"]
    ):
        if state["hover_idx"] != -1:
            state["hover_idx"] = -1
            _render_yearly_bar_chart()
        _hide_tooltip()
        return

    slot_w = geom["plot_w"] / len(rows)
    idx = min(len(rows) - 1, max(0, int((mx - pad["left"]) / slot_w)))
    if state["hover_idx"] != idx:
        state["hover_idx"] = idx
        _render_yearly_bar_chart()
    row = rows[idx]
    _position_tooltip(
        event.clientX,
        event.clientY,
        f"<div><strong>Year:</strong> {html.escape(row['year'])}</div>"
        f"<div><strong>Win/Loss:</strong> {format_currency(row['win_loss'])}</div>",
    )


@when("mouseleave", "#yearlyBarCanvas")
def on_yearly_bar_leave(event) -> None:
    _hide_tooltip()
    state = chart_state["yearly_bar"]
    if state["hover_idx"] != -1:
        state["hover_idx"] = -1
        _render_yearly_bar_chart()


def _render_cumulative_line_chart() -> None:
    state = chart_state["cumulative"]
    rows = state["rows"]
    hover_idx = state["hover_idx"]
    canvas = _el("cumulativeLineCanvas")
    colors = _get_theme_colors()
    ctx, width, height = _setup_hidpi_canvas(canvas)

    pad = {"top": 18, "right": 20, "bottom": 38, "left": 68}
    plot_w = width - pad["left"] - pad["right"]
    plot_h = height - pad["top"] - pad["bottom"]

    vals = [r["cumulative"] for r in rows]
    raw_min = min([0.0] + vals)
    raw_max = max([0.0] + vals)
    ticks, t_min, t_max = _nice_ticks(raw_min, raw_max, 6)
    y_denom = (t_max - t_min) or 1.0

    def y_scale(v: float) -> float:
        return pad["top"] + ((t_max - v) / y_denom) * plot_h

    n = len(rows)

    def x_scale(idx: int) -> float:
        if n <= 1:
            return pad["left"] + plot_w / 2.0
        return pad["left"] + (idx / (n - 1)) * plot_w

    state["geom"] = {
        "pad": pad,
        "width": width,
        "height": height,
        "plot_w": plot_w,
        "x_coords": [x_scale(i) for i in range(n)],
    }

    ctx.clearRect(0, 0, width, height)
    ctx.font = "11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"

    for t in ticks:
        y = y_scale(t)
        is_zero = abs(t) < 1e-9
        ctx.strokeStyle = colors["axis"] if is_zero else colors["grid"]
        ctx.lineWidth = 1.2 if is_zero else 1.0
        ctx.beginPath()
        ctx.moveTo(pad["left"], y)
        ctx.lineTo(width - pad["right"], y)
        ctx.stroke()

        ctx.fillStyle = colors["axis"]
        ctx.textAlign = "right"
        ctx.textBaseline = "middle"
        ctx.fillText(format_compact_currency(t), pad["left"] - 8, y)

    if n == 0:
        return

    ctx.strokeStyle = colors["blue"]
    ctx.lineWidth = 2.4
    ctx.beginPath()
    for idx, row in enumerate(rows):
        x = x_scale(idx)
        y = y_scale(row["cumulative"])
        if idx == 0:
            ctx.moveTo(x, y)
        else:
            ctx.lineTo(x, y)
    ctx.stroke()

    step = max(1, math.ceil(n / 10))
    for idx, row in enumerate(rows):
        x = x_scale(idx)
        y = y_scale(row["cumulative"])
        ctx.fillStyle = colors["blue"]
        ctx.beginPath()
        ctx.arc(x, y, 6 if hover_idx == idx else 4, 0, math.pi * 2)
        ctx.fill()

        if hover_idx == idx:
            ctx.strokeStyle = colors["surface"]
            ctx.lineWidth = 2
            ctx.stroke()

        if idx % step == 0 or idx == n - 1:
            ctx.fillStyle = colors["axis"]
            ctx.textAlign = "center"
            ctx.textBaseline = "top"
            ctx.fillText(row["year"], x, height - pad["bottom"] + 10)


@when("mousemove", "#cumulativeLineCanvas")
def on_cumulative_move(event) -> None:
    state = chart_state["cumulative"]
    rows = state["rows"]
    geom = state["geom"]
    if not rows or not geom:
        return
    rect = _el("cumulativeLineCanvas").getBoundingClientRect()
    mx = event.clientX - rect.left
    my = event.clientY - rect.top
    pad = geom["pad"]
    if (
        mx < pad["left"] - 10
        or mx > geom["width"] - pad["right"] + 10
        or my < pad["top"]
        or my > geom["height"] - pad["bottom"]
    ):
        if state["hover_idx"] != -1:
            state["hover_idx"] = -1
            _render_cumulative_line_chart()
        _hide_tooltip()
        return

    x_coords = geom["x_coords"]
    best_idx = min(range(len(x_coords)), key=lambda i: abs(mx - x_coords[i]))
    if state["hover_idx"] != best_idx:
        state["hover_idx"] = best_idx
        _render_cumulative_line_chart()
    row = rows[best_idx]
    _position_tooltip(
        event.clientX,
        event.clientY,
        f"<div><strong>Year:</strong> {html.escape(row['year'])}</div>"
        f"<div><strong>Cumulative:</strong> {format_currency(row['cumulative'])}</div>",
    )


@when("mouseleave", "#cumulativeLineCanvas")
def on_cumulative_leave(event) -> None:
    _hide_tooltip()
    state = chart_state["cumulative"]
    if state["hover_idx"] != -1:
        state["hover_idx"] = -1
        _render_cumulative_line_chart()


def _render_price_series_chart() -> None:
    state = chart_state["price_series"]
    index_data: List[IndexData] = state["index_data"]
    trade_results = state["trade_results"]
    hover_pt = state["hover_pt"]
    canvas = _el("priceSeriesCanvas")
    colors = _get_theme_colors()
    ctx, width, height = _setup_hidpi_canvas(canvas)

    if not index_data:
        ctx.clearRect(0, 0, width, height)
        return

    pad = {"top": 18, "right": 20, "bottom": 38, "left": 68}
    plot_w = width - pad["left"] - pad["right"]
    plot_h = height - pad["top"] - pad["bottom"]

    ordinals = [bar.date.toordinal() for bar in index_data]
    min_ord = ordinals[0]
    max_ord = ordinals[-1]
    ord_span = (max_ord - min_ord) or 1

    min_price = min(bar.close for bar in index_data)
    max_price = max(bar.close for bar in index_data)
    if trade_results:
        min_price = min(min_price, min(tr.fail for tr in trade_results))
        max_price = max(max_price, max(tr.fail for tr in trade_results))

    ticks, t_min, t_max = _nice_ticks(min_price, max_price, 6)
    y_denom = (t_max - t_min) or 1.0

    def x_scale(ord_val: float) -> float:
        return pad["left"] + ((ord_val - min_ord) / ord_span) * plot_w

    def y_scale(price: float) -> float:
        return pad["top"] + ((t_max - price) / y_denom) * plot_h

    fail_pts = [
        {
            "fail_date": tr.fail_date.isoformat(),
            "strike": tr.strike,
            "fail": tr.fail,
            "x": x_scale(tr.fail_date.toordinal()),
            "y": y_scale(tr.fail),
        }
        for tr in trade_results
    ]
    state["fail_pts"] = fail_pts
    state["geom"] = {
        "pad": pad,
        "width": width,
        "height": height,
        "plot_w": plot_w,
        "ordinals": ordinals,
        "min_ord": min_ord,
        "ord_span": ord_span,
        "t_max": t_max,
        "y_denom": y_denom,
        "plot_h": plot_h,
    }

    ctx.clearRect(0, 0, width, height)
    ctx.font = "11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"

    for t in ticks:
        y = y_scale(t)
        ctx.strokeStyle = colors["grid"]
        ctx.lineWidth = 1.0
        ctx.beginPath()
        ctx.moveTo(pad["left"], y)
        ctx.lineTo(width - pad["right"], y)
        ctx.stroke()

        ctx.fillStyle = colors["axis"]
        ctx.textAlign = "right"
        ctx.textBaseline = "middle"
        ctx.fillText(f"{t:,.2f}".rstrip("0").rstrip("."), pad["left"] - 8, y)

    x_tick_count = min(8, max(2, int(plot_w // 110)))
    for k in range(x_tick_count):
        frac = 0.0 if x_tick_count == 1 else k / (x_tick_count - 1)
        tick_ord = round(min_ord + frac * ord_span)
        label = date.fromordinal(tick_ord).isoformat()
        ctx.fillStyle = colors["axis"]
        ctx.textAlign = "left" if k == 0 else ("right" if k == x_tick_count - 1 else "center")
        ctx.textBaseline = "top"
        ctx.fillText(label, pad["left"] + frac * plot_w, height - pad["bottom"] + 10)

    # Price line
    ctx.strokeStyle = colors["blue"]
    ctx.lineWidth = 1.6
    ctx.beginPath()
    for i, bar in enumerate(index_data):
        x = x_scale(ordinals[i])
        y = y_scale(bar.close)
        if i == 0:
            ctx.moveTo(x, y)
        else:
            ctx.lineTo(x, y)
    ctx.stroke()

    # Failed trade circles
    for pt in fail_pts:
        ctx.fillStyle = colors["loss"]
        ctx.globalAlpha = 0.9
        ctx.beginPath()
        ctx.arc(pt["x"], pt["y"], 5.5, 0, math.pi * 2)
        ctx.fill()
        ctx.globalAlpha = 1.0
        ctx.strokeStyle = colors["surface"]
        ctx.lineWidth = 1.4
        ctx.stroke()

    # Hover crosshair & dot
    if hover_pt:
        ctx.strokeStyle = colors["axis"]
        ctx.lineWidth = 1.0
        ctx.setLineDash(to_js([4, 4]))
        ctx.beginPath()
        ctx.moveTo(hover_pt["x"], pad["top"])
        ctx.lineTo(hover_pt["x"], height - pad["bottom"])
        ctx.stroke()
        ctx.setLineDash(to_js([]))

        ctx.fillStyle = colors["loss"] if hover_pt["is_fail"] else colors["blue"]
        ctx.beginPath()
        ctx.arc(hover_pt["x"], hover_pt["y"], 7.5 if hover_pt["is_fail"] else 4.5, 0, math.pi * 2)
        ctx.fill()
        ctx.strokeStyle = colors["surface"]
        ctx.lineWidth = 2.0
        ctx.stroke()


@when("mousemove", "#priceSeriesCanvas")
def on_price_series_move(event) -> None:
    state = chart_state["price_series"]
    index_data: List[IndexData] = state["index_data"]
    geom = state["geom"]
    if not index_data or not geom:
        return

    rect = _el("priceSeriesCanvas").getBoundingClientRect()
    mx = event.clientX - rect.left
    my = event.clientY - rect.top
    pad = geom["pad"]

    if (
        mx < pad["left"]
        or mx > geom["width"] - pad["right"]
        or my < pad["top"]
        or my > geom["height"] - pad["bottom"]
    ):
        if state["hover_pt"] is not None:
            state["hover_pt"] = None
            _render_price_series_chart()
        _hide_tooltip()
        return

    nearest_fail = None
    nearest_dist = 14.0
    for pt in state["fail_pts"]:
        dist = math.hypot(mx - pt["x"], my - pt["y"])
        if dist < nearest_dist:
            nearest_dist = dist
            nearest_fail = pt

    if nearest_fail is not None:
        state["hover_pt"] = {"x": nearest_fail["x"], "y": nearest_fail["y"], "is_fail": True}
        _render_price_series_chart()
        _position_tooltip(
            event.clientX,
            event.clientY,
            f"<div><strong>Fail Date:</strong> {nearest_fail['fail_date']}</div>"
            f"<div><strong>Strike:</strong> {format_number(nearest_fail['strike'])}</div>"
            f"<div><strong>Fail Low:</strong> {format_number(nearest_fail['fail'])}</div>",
        )
        return

    ordinals = geom["ordinals"]
    target_ord = geom["min_ord"] + ((mx - pad["left"]) / geom["plot_w"]) * geom["ord_span"]
    lo = bisect.bisect_left(ordinals, target_ord)
    if lo >= len(ordinals):
        lo = len(ordinals) - 1
    elif lo > 0 and abs(ordinals[lo - 1] - target_ord) < abs(ordinals[lo] - target_ord):
        lo -= 1

    bar = index_data[lo]
    x = pad["left"] + ((ordinals[lo] - geom["min_ord"]) / geom["ord_span"]) * geom["plot_w"]
    y = pad["top"] + ((geom["t_max"] - bar.close) / geom["y_denom"]) * geom["plot_h"]
    state["hover_pt"] = {"x": x, "y": y, "is_fail": False}
    _render_price_series_chart()
    _position_tooltip(
        event.clientX,
        event.clientY,
        f"<div><strong>Date:</strong> {bar.date.isoformat()}</div>"
        f"<div><strong>Close:</strong> {format_number(bar.close)}</div>",
    )


@when("mouseleave", "#priceSeriesCanvas")
def on_price_series_leave(event) -> None:
    _hide_tooltip()
    state = chart_state["price_series"]
    if state["hover_pt"] is not None:
        state["hover_pt"] = None
        _render_price_series_chart()


def render_charts(index_data: List[IndexData], summary: AnalysisSummary) -> None:
    if summary.yearly_results:
        _el("chartsGrid").classList.remove("hidden")
        cumulative = 0.0
        yearly_rows = []
        for item in summary.yearly_results:
            cumulative += item.win_loss
            yearly_rows.append(
                {
                    "year": item.year,
                    "win_loss": round(item.win_loss, 2),
                    "cumulative": round(cumulative, 2),
                }
            )
        chart_state["yearly_bar"]["rows"] = yearly_rows
        chart_state["yearly_bar"]["hover_idx"] = -1
        chart_state["cumulative"]["rows"] = yearly_rows
        chart_state["cumulative"]["hover_idx"] = -1
        _render_yearly_bar_chart()
        _render_cumulative_line_chart()
    else:
        _el("chartsGrid").classList.add("hidden")

    if index_data:
        chart_state["price_series"]["index_data"] = index_data
        chart_state["price_series"]["trade_results"] = summary.trade_results
        chart_state["price_series"]["hover_pt"] = None
        _render_price_series_chart()


# --- Tables & CSV download ---
def render_failed_trades_table() -> None:
    if last_summary is None:
        return
    tbody = document.querySelector("#failedTradesTable tbody")
    rows = list(last_summary.trade_results)

    if not rows:
        _el("noFailsNotice").classList.remove("hidden")
        _el("failedTradesTableWrap").classList.add("hidden")
        _el("exportFailsBtn").classList.add("hidden")
        tbody.innerHTML = ""
        return

    _el("noFailsNotice").classList.add("hidden")
    _el("failedTradesTableWrap").classList.remove("hidden")
    _el("exportFailsBtn").classList.remove("hidden")

    key = sort_state["fails"]["key"]
    reverse = sort_state["fails"]["dir"] == "desc"
    rows.sort(key=lambda r: getattr(r, key), reverse=reverse)

    html_rows = [
        "<tr>"
        f"<td>{'true' if r.success else 'false'}</td>"
        f"<td>{r.trade_date.isoformat()}</td>"
        f"<td>{r.fail_date.isoformat()}</td>"
        f'<td class="num">{format_number(r.strike)}</td>'
        f'<td class="num">{format_number(r.fail)}</td>'
        "</tr>"
        for r in rows
    ]
    tbody.innerHTML = "".join(html_rows)


def render_yearly_table() -> None:
    if last_summary is None:
        return
    tbody = document.querySelector("#yearlyBreakdownTable tbody")
    rows = list(last_summary.yearly_results)

    if not rows:
        _el("exportYearlyBtn").classList.add("hidden")
        tbody.innerHTML = ""
        return

    _el("exportYearlyBtn").classList.remove("hidden")
    key = sort_state["yearly"]["key"]
    reverse = sort_state["yearly"]["dir"] == "desc"
    rows.sort(key=lambda y: getattr(y, key), reverse=reverse)

    html_rows = []
    for y in rows:
        cls = "val-gain" if y.win_loss >= 0 else "val-loss"
        html_rows.append(
            "<tr>"
            f"<td>{html.escape(y.year)}</td>"
            f'<td class="num {cls}">{format_currency(y.win_loss)}</td>'
            "</tr>"
        )
    tbody.innerHTML = "".join(html_rows)


@when("click", "#failedTradesTable thead th")
def on_sort_fails(event) -> None:
    th = event.target.closest("th")
    if not th:
        return
    key = th.getAttribute("data-sort")
    if not key:
        return
    if sort_state["fails"]["key"] == key:
        sort_state["fails"]["dir"] = "desc" if sort_state["fails"]["dir"] == "asc" else "asc"
    else:
        sort_state["fails"] = {"key": key, "dir": "asc"}
    render_failed_trades_table()


@when("click", "#yearlyBreakdownTable thead th")
def on_sort_yearly(event) -> None:
    th = event.target.closest("th")
    if not th:
        return
    key = th.getAttribute("data-sort")
    if not key:
        return
    if sort_state["yearly"]["key"] == key:
        sort_state["yearly"]["dir"] = "desc" if sort_state["yearly"]["dir"] == "asc" else "asc"
    else:
        sort_state["yearly"] = {"key": key, "dir": "asc"}
    render_yearly_table()


def _download_csv(filename: str, headers: List[str], rows: List[List[Any]]) -> None:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    csv_text = buf.getvalue()

    blob = window.Blob.new(to_js([csv_text]), to_js({"type": "text/csv;charset=utf-8;"}))
    url = window.URL.createObjectURL(blob)
    link = document.createElement("a")
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    window.URL.revokeObjectURL(url)


@when("click", "#exportFailsBtn")
def on_export_fails(event) -> None:
    if not last_summary or not last_summary.trade_results:
        return
    _download_csv(
        "failed_trades.csv",
        ["Success", "Trade Date", "Fail Date", "Strike", "Fail"],
        [
            [
                r.success,
                r.trade_date.isoformat(),
                r.fail_date.isoformat(),
                f"{r.strike:.2f}",
                f"{r.fail:.2f}",
            ]
            for r in last_summary.trade_results
        ],
    )


@when("click", "#exportYearlyBtn")
def on_export_yearly(event) -> None:
    if not last_summary or not last_summary.yearly_results:
        return
    _download_csv(
        "yearly_breakdown.csv",
        ["Year", "Yearly Breakdown $"],
        [[y.year, f"{y.win_loss:.2f}"] for y in last_summary.yearly_results],
    )


# --- Run Analysis ---
def render_results(summary: AnalysisSummary, config: ContractData) -> None:
    global last_summary
    last_summary = summary

    mode_label = "Compounded" if config.compound_gains else "Fixed Contracts"
    _el("resultsTitle").textContent = f"Monthly Analysis Results ({mode_label})"

    _el("metricTradesFails").textContent = f"{summary.total_trades} / {summary.total_failed}"
    _el("metricGains").textContent = format_currency(summary.balance)
    _el("metricLosses").textContent = format_currency(summary.failed)

    final_el = _el("metricFinal")
    final_el.textContent = format_currency(summary.win_loss)
    final_el.className = "metric-value " + ("positive" if summary.win_loss >= 0 else "negative")

    yearly_el = _el("metricYearly")
    yearly_el.textContent = format_currency(summary.yearly_win_loss)
    yearly_el.className = "metric-value " + ("positive" if summary.yearly_win_loss >= 0 else "negative")

    _el("resultsSection").classList.remove("hidden")
    render_charts(loaded_index_data, summary)
    render_failed_trades_table()
    render_yearly_table()


@when("submit", "#analysisForm")
def on_analysis_submit(event) -> None:
    event.preventDefault()
    if not loaded_index_data:
        show_banner("validationBanner", "Please upload or load a CSV data file first.", "warn")
        return
    try:
        config = read_config()
        hide_banner("validationBanner")
        summary = run_monthly_analysis(loaded_index_data, config)
        render_results(summary, config)
    except Exception as exc:
        show_banner("validationBanner", str(exc), "error")


# --- Theme & Resize ---
def apply_theme(theme: str) -> None:
    toggle_btn = _el("themeToggle")
    if theme == "dark":
        document.documentElement.setAttribute("data-theme", "dark")
        toggle_btn.textContent = "Light Mode"
    else:
        document.documentElement.removeAttribute("data-theme")
        toggle_btn.textContent = "Dark Mode"
    try:
        window.localStorage.setItem("options_analysis_theme", theme)
    except Exception:
        pass
    if last_summary is not None and loaded_index_data:
        render_charts(loaded_index_data, last_summary)


@when("click", "#themeToggle")
def on_theme_toggle(event) -> None:
    is_dark = document.documentElement.getAttribute("data-theme") == "dark"
    apply_theme("light" if is_dark else "dark")


def _do_resize() -> None:
    if last_summary is not None and loaded_index_data:
        render_charts(loaded_index_data, last_summary)


_do_resize_proxy = create_proxy(_do_resize)


def _on_window_resize(event) -> None:
    global _resize_timer_id
    if _resize_timer_id is not None:
        window.clearTimeout(_resize_timer_id)
    _resize_timer_id = int(window.setTimeout(_do_resize_proxy, 80))


window.addEventListener("resize", create_proxy(_on_window_resize))


# --- Initialization ---
async def init_app() -> None:
    saved_theme = "light"
    try:
        saved_theme = str(window.localStorage.getItem("options_analysis_theme") or "light")
    except Exception:
        saved_theme = "light"
    apply_theme(saved_theme)
    on_reset_defaults(None)

    _el("runAnalysisBtn").disabled = False
    _el("pyLoadingBanner").classList.add("hidden")

    if str(window.location.protocol) in ("http:", "https:"):
        try:
            resp = await fetch("HistoricalPrices.csv")
            if resp.ok and not loaded_index_data:
                text = await resp.text()
                _el("presetSelect").value = "HistoricalPrices.csv"
                load_csv_text(str(text), "HistoricalPrices.csv")
        except Exception:
            pass


asyncio.create_task(init_app())
