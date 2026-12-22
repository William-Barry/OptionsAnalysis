"""Python conversion of the OptionsAnalysis Blazor application logic."""

from __future__ import annotations

import argparse
import csv
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, List, Optional, TextIO, Union


@dataclass
class ContractData:
    """Configuration parameters for option contract analysis."""

    starting_equity : float = 2500.0
    credit: float = 0.20
    contracts: float = 10.0
    monthly_delta: float = 0.09
    contract_cost: float = 500.0
    max_fail_delta: float = 0.02
    min_fail_delta: float = 0.01
    fail_percent_loss: float = 0.20
    compound_gains: bool = True
    max_contracts_per_month: Optional[float] = None


@dataclass
class IndexData:
    """Daily OHLC index price bar."""

    date: date
    open: float = 0.0
    high: float = 0.0
    low: float = 0.0
    close: float = 0.0
    years: float = 0.0


@dataclass
class YearlyTradeResult:
    """Aggregated profit/loss for a calendar year."""

    year: str = ""
    win_loss: float = 0.0


@dataclass
class TradeResult:
    """Details of a single failed trade."""

    trade_date: date
    fail_date: date
    success: bool = True
    strike: float = 0.0
    fail: float = 0.0


@dataclass
class AnalysisSummary:
    """Full output of an options analysis run."""

    trade_results: List[TradeResult] = field(default_factory=list)
    yearly_results: List[YearlyTradeResult] = field(default_factory=list)
    total_trades: int = 0
    total_failed: int = 0
    balance: float = 0.0
    failed: float = 0.0
    win_loss: float = 0.0
    yearly_win_loss: float = 0.0
    years: int = 0
    starting_equity: float = 2500.0


def _parse_date(raw_date: str) -> date:
    """Parse MM/DD/YY (from the original app) as well as MM/DD/YYYY or YYYY-MM-DD."""
    cleaned = raw_date.strip()
    parts = cleaned.split("/")
    if len(parts) == 3:
        month, day, year_part = (p.strip() for p in parts)
        year = int(f"20{year_part}") if len(year_part) == 2 else int(year_part)
        return date(year, int(month), int(day))

    return datetime.fromisoformat(cleaned).date()


def parse_index_csv(source: Union[str, Path, TextIO, Iterable[str]]) -> List[IndexData]:
    """Parse OHLC CSV data skipping the header row.

    Expected columns: Date, Open, High, Low, Close.
    """
    if isinstance(source, Path):
        text = source.read_text(encoding="utf-8-sig")
        lines = text.splitlines()
    elif isinstance(source, str):
        lines = source.splitlines()
    elif hasattr(source, "read"):
        text = source.read()
        lines = text.splitlines()
    else:
        lines = list(source)

    index_data: List[IndexData] = []
    reader = csv.reader(lines)
    # Skip header row (matching original `for (int i = 1; i < lines.Length; i++)`)
    next(reader, None)

    for row in reader:
        if not row or len(row) < 5 or not any(cell.strip() for cell in row):
            continue
        index_data.append(
            IndexData(
                date=_parse_date(row[0]),
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
            )
        )

    index_data.sort(key=lambda bar: bar.date)
    return index_data


def _third_friday(year: int, month: int) -> date:
    """Return the third Friday (standard monthly option expiration) for a month."""
    first_day = date(year, month, 1)
    days_until_friday = (4 - first_day.weekday()) % 7
    return first_day + timedelta(days=days_until_friday + 14)


def find_monthly_dates(index_data: List[IndexData]) -> List[int]:
    """Collect monthly trade indices across `index_data`.

    Uses the third Friday of each month (standard monthly options expiration),
    falling back to the preceding Thursday when the third Friday is missing.
    """
    monthly_indices: List[int] = []
    i = 0
    n = len(index_data)
    while i < n:
        year = index_data[i].date.year
        month = index_data[i].date.month
        third_fri = _third_friday(year, month)
        fallback_thu = third_fri - timedelta(days=1)

        fri_idx = -1
        thu_idx = -1
        while i < n and index_data[i].date.year == year and index_data[i].date.month == month:
            bar_date = index_data[i].date
            if bar_date == third_fri and fri_idx == -1:
                fri_idx = i
            elif bar_date == fallback_thu and thu_idx == -1:
                thu_idx = i
            i += 1

        if fri_idx != -1:
            monthly_indices.append(fri_idx)
        elif thu_idx != -1:
            monthly_indices.append(thu_idx)

    return monthly_indices


def count_years(index_data: List[IndexData]) -> int:
    """Count distinct year transitions present in `index_data`."""
    if not index_data:
        return 0
    year_count = 1
    current_year = index_data[0].date.year
    for entry in index_data:
        if entry.date.year != current_year:
            current_year = entry.date.year
            year_count += 1
    return year_count


def run_monthly_analysis(
    index_data: List[IndexData],
    contract_data: Optional[ContractData] = None,
) -> AnalysisSummary:
    """Run the monthly option trade simulation over the loaded index data."""
    if contract_data is None:
        contract_data = ContractData()

    if not index_data:
        return AnalysisSummary()

    monthly_index = find_monthly_dates(index_data)
    years = count_years(index_data)

    total_trades = 0
    total_failed = 0
    balance = 0.0
    failed = 0.0
    equity = contract_data.starting_equity
    effective_max_contracts = (
        None
        if contract_data.max_contracts_per_month is None
        else max(contract_data.max_contracts_per_month, contract_data.contracts)
    )
    current_year = -1
    yearly_results: List[YearlyTradeResult] = []
    trade_results: List[TradeResult] = []
    current_yearly: Optional[YearlyTradeResult] = None

    for i in range(len(monthly_index) - 1):

        start_idx = monthly_index[i]
        end_idx = monthly_index[i + 1]
        entry_bar = index_data[start_idx]

        if current_year != entry_bar.date.year:
            current_year = entry_bar.date.year
            current_yearly = YearlyTradeResult(year=str(current_year), win_loss=0.0)
            yearly_results.append(current_yearly)

        assert current_yearly is not None

        if contract_data.compound_gains:
            if contract_data.contract_cost > 0:
                affordable_contracts = float(math.floor((equity * 0.5) / contract_data.contract_cost))
            else:
                affordable_contracts = contract_data.contracts
            if effective_max_contracts is not None and affordable_contracts > effective_max_contracts:
                active_contracts = effective_max_contracts
            else:
                active_contracts = affordable_contracts
        else:
            active_contracts = contract_data.contracts

        if active_contracts <= 0:
            active_contracts = 0
            continue

        credit_gain = active_contracts * (contract_data.credit * 100.0)
        loss_amount = active_contracts * (
            contract_data.contract_cost * contract_data.fail_percent_loss
        )

        equity += credit_gain
        current_yearly.win_loss += credit_gain
        balance += credit_gain

        otm = entry_bar.open - (entry_bar.open * contract_data.monthly_delta)
        total_trades += 1

        total_days = end_idx - start_idx
        current_days = total_days

        # the_trade_result.append(
        #     TradeResult(
        #         trade_date
        #         fail_date=index_data[start_idx].date,
        #         success=True,
        #         strike=otm,
        #         fail=index_data[start_idx].low,
        #     )
        # )

        for j in range(start_idx, end_idx):
            fail_otm = otm + (
                entry_bar.open
                * (
                    # contract_data.min_fail_delta
                    # + 
                    (
                        (contract_data.max_fail_delta - contract_data.min_fail_delta)
                        * (current_days / total_days)
                    )
                )
            )
            if index_data[j].low <= fail_otm:
                trade_results.append(
                    TradeResult(
                        trade_date=index_data[start_idx].date,
                        fail_date=index_data[j].date,
                        success=False,
                        strike=otm,
                        fail=index_data[j].low,
                    )
                )
                total_failed += 1
                failed += loss_amount
                equity -= loss_amount
                current_yearly.win_loss -= loss_amount
                break
            current_days -= 1

    win_loss = balance - failed
    yearly_win_loss = win_loss / years if years > 0 else 0.0

    return AnalysisSummary(
        trade_results=trade_results,
        yearly_results=yearly_results,
        total_trades=total_trades,
        total_failed=total_failed,
        balance=balance,
        failed=failed,
        win_loss=win_loss,
        yearly_win_loss=yearly_win_loss,
        years=years,
    )


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run monthly options analysis on a historical OHLC CSV file."
    )
    parser.add_argument("csv_path", type=Path, help="Path to CSV (Date,Open,High,Low,Close)")
    parser.add_argument("--contracts", type=float, default=10.0, help="Starting contracts (default: 10.0)")
    parser.add_argument(
        "--max-contracts-per-month",
        type=float,
        default=None,
        help="Max contracts per month after month 1 when compounding (at least starting contracts)",
    )
    parser.add_argument("--credit", type=float, default=0.25)
    parser.add_argument("--monthly-delta", type=float, default=0.10)
    parser.add_argument("--contract-cost", type=float, default=500.0)
    parser.add_argument("--max-fail-delta", type=float, default=0.02)
    parser.add_argument("--min-fail-delta", type=float, default=0.008)
    parser.add_argument("--fail-percent-loss", type=float, default=0.25)
    parser.add_argument(
        "--compound-gains",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Compound gains by sizing whole contracts from current equity (default: enabled)",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)

    data = parse_index_csv(args.csv_path)
    config = ContractData(
        credit=args.credit,
        contracts=args.contracts,
        monthly_delta=args.monthly_delta,
        contract_cost=args.contract_cost,
        max_fail_delta=args.max_fail_delta,
        min_fail_delta=args.min_fail_delta,
        fail_percent_loss=args.fail_percent_loss,
        compound_gains=args.compound_gains,
        max_contracts_per_month=args.max_contracts_per_month,
    )
    summary = run_monthly_analysis(data, config)

    print(f"Total Trades / Fails: {summary.total_trades} / {summary.total_failed}")
    print(f"Gains: {summary.balance:,.2f}")
    print(f"Losses: {summary.failed:,.2f}")
    print(f"Final (gains/losses): {summary.win_loss:,.2f}")
    print(f"Yearly (gains/losses): {summary.yearly_win_loss:,.2f}")

    if summary.trade_results:
        print("\nFailed Trades:")
        print(f"{'Date':<12} {'Strike':>12} {'Fail':>12}")
        for result in summary.trade_results:
            print(f"{result.fail_date.isoformat():<12} {result.strike:>12.2f} {result.fail:>12.2f}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
