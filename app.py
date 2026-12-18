"""Streamlit web UI for OptionsAnalysis (converted from Pages/Home.razor)."""

import io
import altair as alt
import pandas as pd
import streamlit as st
import csv
from datetime import date, datetime, timedelta
from typing import Iterable, List, Optional, TextIO, Union

from options_analysis import (
    AnalysisSummary,
    ContractData,
    IndexData,
    parse_index_csv,
    run_monthly_analysis,
)


def _render_results_charts(index_data: list[IndexData], summary: AnalysisSummary) -> None:
    """Render visual charts for yearly P&L and failed trades on the index price series."""
    if summary.yearly_results:
        yearly_rows = []
        cumulative = 0.0
        for item in summary.yearly_results:
            cumulative += item.win_loss
            yearly_rows.append(
                {
                    "Year": item.year,
                    "Win/Loss": round(item.win_loss, 2),
                    "Cumulative": round(cumulative, 2),
                    "Outcome": "Gain" if item.win_loss >= 0 else "Loss",
                }
            )
        yearly_df = pd.DataFrame(yearly_rows)

        chart_col1, chart_col2 = st.columns(2)
        with chart_col1:
            st.subheader("Yearly Win/Loss")
            yearly_bar = (
                alt.Chart(yearly_df)
                .mark_bar()
                .encode(
                    x=alt.X("Year:O", sort=None, title="Year"),
                    y=alt.Y("Win/Loss:Q", title="Win/Loss ($)"),
                    color=alt.Color(
                        "Outcome:N",
                        scale=alt.Scale(
                            domain=["Gain", "Loss"], range=["#2ca02c", "#d62728"]
                        ),
                        legend=None,
                    ),
                    tooltip=[
                        alt.Tooltip("Year:O"),
                        alt.Tooltip("Win/Loss:Q", format="$,.2f"),
                    ],
                )
                .properties(height=320)
            )
            st.altair_chart(yearly_bar, width="stretch")

        with chart_col2:
            st.subheader("Cumulative Win/Loss")
            cum_line = (
                alt.Chart(yearly_df)
                .mark_line(point=True, color="#1f77b4")
                .encode(
                    x=alt.X("Year:O", sort=None, title="Year"),
                    y=alt.Y("Cumulative:Q", title="Cumulative ($)"),
                    tooltip=[
                        alt.Tooltip("Year:O"),
                        alt.Tooltip("Cumulative:Q", format="$,.2f"),
                    ],
                )
                .properties(height=320)
            )
            st.altair_chart(cum_line, width="stretch")

    if index_data:
        st.subheader("Index Close & Failed Trades")
        price_df = pd.DataFrame(
            {
                "Date": pd.to_datetime([bar.date for bar in index_data]),
                "Close": [bar.close for bar in index_data],
            }
        )
        price_line = (
            alt.Chart(price_df)
            .mark_line(color="#1f77b4")
            .encode(
                x=alt.X("Date:T", title="Date"),
                y=alt.Y("Close:Q", title="Price", scale=alt.Scale(zero=False)),
                tooltip=[
                    alt.Tooltip("Date:T", format="%Y-%m-%d"),
                    alt.Tooltip("Close:Q", format=",.2f"),
                ],
            )
        )
        chart: alt.Chart | alt.LayerChart = price_line
        if summary.trade_results:
            fails_df = pd.DataFrame(
                {
                    "Date": pd.to_datetime([r.fail_date for r in summary.trade_results]),
                    "Fail": [round(r.fail, 2) for r in summary.trade_results],
                    "Strike": [round(r.strike, 2) for r in summary.trade_results],
                }
            )
            fail_points = (
                alt.Chart(fails_df)
                .mark_circle(size=90, color="#d62728", opacity=0.9)
                .encode(
                    x=alt.X("Date:T"),
                    y=alt.Y("Fail:Q"),
                    tooltip=[
                        alt.Tooltip("Date:T", title="Fail Date", format="%Y-%m-%d"),
                        alt.Tooltip("Strike:Q", format=",.2f"),
                        alt.Tooltip("Fail:Q", title="Fail Low", format=",.2f"),
                    ],
                )
            )
            chart = alt.layer(price_line, fail_points)
        st.altair_chart(chart.properties(height=360), width="stretch")


def main() -> None:
    st.set_page_config(page_title="Option Analysis Test", layout="wide")
    st.title("Options Analysis")

    uploaded_file = st.file_uploader("Load Data (CSV)", type=["csv", "txt"])

    defaults = ContractData()

    col1, col2, col3 = st.columns(3)
    with col1:
        contracts = st.number_input(
            "Starting Contracts", value=defaults.contracts, min_value=0.0, step=1.0
        )
        monthly_delta = st.number_input(
            "Monthly Delta (%)",
            value=defaults.monthly_delta * 100.0,
            step=1.0,
            format="%.2f",
        )
        default_max_contracts = (
            max(50.0, contracts)
            if defaults.max_contracts_per_month is None
            else max(defaults.max_contracts_per_month, contracts)
        )
        if "max_contracts_per_month" not in st.session_state:
            st.session_state["max_contracts_per_month"] = default_max_contracts
        elif st.session_state["max_contracts_per_month"] < contracts:
            st.session_state["max_contracts_per_month"] = contracts
        max_contracts_per_month = st.number_input(
            "Max Contracts Per Month",
            min_value=contracts,
            step=1.0,
            key="max_contracts_per_month",
            help="Maximum contracts per month after the first month when Compound Gains is enabled. Must be at least Starting Contracts and is capped by available equity.",
        )
    with col2:
        credit = st.number_input(
            "Contract Credit", value=defaults.credit, step=0.05, format="%.4f"
        )
        min_fail_delta = st.number_input(
            "Min Fail Delta (%)",
            value=defaults.min_fail_delta * 100.0,
            step=0.1,
            format="%.2f",
        )
        fail_percent_loss = st.number_input(
            "Fail Percent Loss", value=defaults.fail_percent_loss, step=0.05, format="%.4f"
        )
    with col3:
        contract_cost = st.number_input(
            "Contract Cost", value=defaults.contract_cost, step=50.0
        )
        max_fail_delta = st.number_input(
            "Max Fail Delta (%)",
            value=defaults.max_fail_delta * 100.0,
            step=0.5,
            format="%.2f",
        )
        starting_equity = st.number_input(
            "Starting Equity", value=defaults.starting_equity, step=50.0
        )

    compound_gains = st.toggle(
        "Compound Gains",
        value=defaults.compound_gains,
        help="Scale whole contracts each month based on accumulated equity (floor(equity / contract cost)).",
    )

    run_monthly = st.button("Run Monthly Analysis", type="primary")

    if run_monthly:
        if uploaded_file is None:
            st.warning("Please upload a CSV data file first.")
            return

        text_stream = io.StringIO(uploaded_file.getvalue().decode("utf-8-sig"))
        index_data = parse_index_csv(text_stream)

        config = ContractData(
            starting_equity=starting_equity,
            credit=credit,
            contracts=contracts,
            monthly_delta=monthly_delta / 100.0,
            contract_cost=contract_cost,
            max_fail_delta=max_fail_delta / 100.0,
            min_fail_delta=min_fail_delta / 100.0,
            fail_percent_loss=fail_percent_loss,
            compound_gains=compound_gains,
            max_contracts_per_month=max_contracts_per_month,
        )
        mode_label = "Compounded" if compound_gains else "Fixed Contracts"
        st.subheader(f"Monthly Analysis Results ({mode_label})")
        summary = run_monthly_analysis(index_data, config)

        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Trades / Fails", f"{summary.total_trades} / {summary.total_failed}")
        m2.metric("Gains", f"${summary.balance:,.2f}")
        m3.metric("Losses", f"${summary.failed:,.2f}")
        m4.metric("Final (Gains/Losses)", f"${summary.win_loss:,.2f}")
        m5.metric("Yearly (Gains/Losses)", f"${summary.yearly_win_loss:,.2f}")

        _render_results_charts(index_data, summary)

        if not summary.trade_results:
            st.info("Nothing to see here. . . (0 failed trades)")
        else:
            st.subheader("Failed Trades")
            st.dataframe(
                [
                    {
                        "Success": r.success,
                        "Trade Date": r.trade_date,
                        "Fail Date": r.fail_date.isoformat(),
                        "Strike": round(r.strike, 2),
                        "Fail": round(r.fail, 2),
                    }
                    for r in summary.trade_results
                ],
                hide_index=True,
            )

        if summary.yearly_results:
            st.subheader("Yearly Breakdown")
            st.dataframe(
                [
                    {"Year": y.year, "Yearly Breakdown $": round(y.win_loss, 2)}
                    for y in summary.yearly_results
                ],
                column_config={
                    "Yearly Breakdown $": st.column_config.NumberColumn(
                        "Yearly Breakdown $", format="dollar"
                    )
                },
                hide_index=True,
            )


def _parse_date(raw_date: str) -> date:
    """Parse MM/DD/YY (from the original app) as well as MM/DD/YYYY or YYYY-MM-DD."""
    cleaned = raw_date.strip()
    parts = cleaned.split("/")
    if len(parts) == 3:
        month, day, year_part = (p.strip() for p in parts)
        year = int(f"20{year_part}") if len(year_part) == 2 else int(year_part)
        return date(year, int(month), int(day))

    return datetime.fromisoformat(cleaned).date()

def main_no_streamlit() -> None:
    defaults = ContractData()
    index_data: List[IndexData] = []
    with open('./HistoricalPrices.csv', "r") as file:
        reader = csv.reader(file)
        next(reader, None)
        for row in reader:
            if not row or len(row) < 5 or not any(cell.strip() for cell in row):
                continue
            index_data.insert(0,
                IndexData(
                    date=_parse_date(row[0]),
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                )
            )            
            pass
        pass
    pass

    config = ContractData(
        credit=defaults.credit,
        contracts=defaults.contracts,
        monthly_delta=defaults.monthly_delta / 100.0,
        contract_cost=defaults.contract_cost,
        max_fail_delta=defaults.max_fail_delta / 100.0,
        min_fail_delta=defaults.min_fail_delta / 100.0,
        fail_percent_loss=defaults.fail_percent_loss,
        compound_gains=defaults.compound_gains,
        max_contracts_per_month=defaults.max_contracts_per_month,
    )
    # mode_label = "Compounded" if defaults.compound_gains else "Fixed Contracts"
    # st.subheader(f"Monthly Analysis Results ({mode_label})")
    summary = run_monthly_analysis(index_data, config)

    # m1, m2, m3, m4, m5 = st.columns(5)
    # m1.metric("Trades / Fails", f"{summary.total_trades} / {summary.total_failed}")
    # m2.metric("Gains", f"${summary.balance:,.2f}")
    # m3.metric("Losses", f"${summary.failed:,.2f}")
    # m4.metric("Final (Gains/Losses)", f"${summary.win_loss:,.2f}")
    # m5.metric("Yearly (Gains/Losses)", f"${summary.yearly_win_loss:,.2f}")

    # _render_results_charts(index_data, summary)

    # if not summary.trade_results:
    #     st.info("Nothing to see here. . . (0 failed trades)")
    # else:
    #     st.subheader("Failed Trades")
    #     st.dataframe(
    #         [
    #             {
    #                 "Success": r.success,
    #                 "Trade Date": r.trade_date,
    #                 "Fail Date": r.fail_date.isoformat(),
    #                 "Strike": round(r.strike, 2),
    #                 "Fail": round(r.fail, 2),
    #             }
    #             for r in summary.trade_results
    #         ],
    #         hide_index=True,
    #     )


if __name__ == "__main__":
    # main_no_streamlit()
    main()
