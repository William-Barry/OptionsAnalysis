"""Unit tests for the Python OptionsAnalysis conversion."""

from datetime import date
from pathlib import Path

from options_analysis import (
    ContractData,
    IndexData,
    count_years,
    find_monthly_dates,
    main,
    parse_index_csv,
    run_monthly_analysis,
)


SAMPLE_CSV = """Date,Open,High,Low,Close
01/05/24,100.0,102.0,99.0,101.0
01/08/24,101.0,103.0,100.0,102.0
01/09/24,102.0,104.0,101.0,103.0
01/10/24,103.0,105.0,102.0,104.0
01/11/24,104.0,106.0,103.0,105.0
01/12/24,105.0,107.0,90.0,91.0
01/18/24,91.0,95.0,90.0,94.0
01/22/24,94.0,96.0,93.0,95.0
01/26/24,95.0,97.0,94.0,96.0
"""

MONTHLY_SAMPLE_CSV = """Date,Open,High,Low,Close
11/14/24,98.0,100.0,97.0,99.0
01/16/25,100.0,101.0,99.0,100.5
01/17/25,100.0,102.0,98.0,101.0
02/10/25,101.0,103.0,99.0,102.0
02/21/25,105.0,106.0,88.0,89.0
03/21/25,90.0,93.0,89.0,92.0
04/17/25,92.0,94.0,91.0,93.0
"""


def test_parse_index_csv_mm_dd_yy():
    rows = parse_index_csv(SAMPLE_CSV)
    assert len(rows) == 9
    assert rows[0] == IndexData(
        date=date(2024, 1, 5), open=100.0, high=102.0, low=99.0, close=101.0
    )
    assert rows[-1].date == date(2024, 1, 26)


def test_count_years():
    rows = [
        IndexData(date=date(2023, 12, 29)),
        IndexData(date=date(2024, 1, 2)),
        IndexData(date=date(2024, 12, 31)),
        IndexData(date=date(2025, 1, 3)),
    ]
    assert count_years(rows) == 3
    assert count_years([]) == 0


def test_find_monthly_dates_prefers_third_friday_and_falls_back_to_thursday():
    rows = parse_index_csv(MONTHLY_SAMPLE_CSV)
    # 2024-11-15 is 3rd Fri (missing) -> falls back to Thu 2024-11-14 (idx 0)
    # 2025-01-17 is 3rd Fri (idx 2; prefers Fri over Thu 2025-01-16)
    # 2025-02-21 is 3rd Fri (idx 4)
    # 2025-03-21 is 3rd Fri (idx 5)
    # 2025-04-18 is 3rd Fri (missing Good Friday) -> falls back to Thu 2025-04-17 (idx 6)
    assert find_monthly_dates(rows) == [0, 2, 4, 5, 6]


def test_run_monthly_analysis_compounds_gains_by_default():
    rows = parse_index_csv(MONTHLY_SAMPLE_CSV)
    # Starting equity: 10 * 500 = 5000. No max cap by default.
    # 1. Nov 14 2024 -> Jan 17 2025: starting=10 contracts, +250, equity=5250 -> PASS
    # 2. Jan 17 2025 -> Feb 21 2025: floor(5250/500)=10 contracts, +250, equity=5500 -> PASS
    # 3. Feb 21 2025 -> Mar 21 2025: floor(5500/500)=11 contracts, +275 - 1375, equity=4400 -> FAIL
    # 4. Mar 21 2025 -> Apr 17 2025: floor(4400/500)=8 contracts, +200, equity=4600 -> PASS
    config = ContractData(
        contracts=10.0,
        credit=0.25,
        monthly_delta=0.10,
        contract_cost=500.0,
        fail_percent_loss=0.25,
    )
    summary = run_monthly_analysis(rows, config)

    assert summary.total_trades == 4
    assert summary.total_failed == 1
    assert summary.balance == 975.0
    assert summary.failed == 1375.0
    assert summary.win_loss == -400.0
    assert summary.years == 2
    assert summary.yearly_win_loss == -200.0
    assert len(summary.trade_results) == 1
    assert summary.trade_results[0].fail_date == date(2025, 2, 21)
    assert round(summary.trade_results[0].strike, 2) == 94.50
    assert summary.trade_results[0].fail == 88.0
    assert [(y.year, y.win_loss) for y in summary.yearly_results] == [
        ("2024", 250.0),
        ("2025", -650.0),
    ]


def test_run_monthly_analysis_caps_compounding_at_max_contracts_per_month():
    rows = parse_index_csv(MONTHLY_SAMPLE_CSV)
    # Starting contracts = 10, Max Contracts Per Month = 11 with higher credit so equity grows to 13+ contracts.
    # Starting equity: 10 * 500 = 5000.
    # 1. Nov 14 2024: starting=10 contracts, +1000, equity=6000 -> PASS
    # 2. Jan 17 2025: floor(6000/500)=12 -> capped at 11! +1100, equity=7100 -> PASS
    # 3. Feb 21 2025: floor(7100/500)=14 -> capped at 11! +1100 - 1375, equity=6825 -> FAIL
    # 4. Mar 21 2025: floor(6825/500)=13 -> capped at 11! +1100, equity=7925 -> PASS
    config = ContractData(
        contracts=10.0,
        max_contracts_per_month=11.0,
        credit=1.0,
        monthly_delta=0.10,
        contract_cost=500.0,
        fail_percent_loss=0.25,
    )
    summary = run_monthly_analysis(rows, config)

    assert summary.total_trades == 4
    assert summary.total_failed == 1
    assert summary.balance == 4300.0
    assert summary.failed == 1375.0
    assert summary.win_loss == 2925.0


def test_run_monthly_analysis_max_contracts_enforces_at_least_starting_contracts():
    rows = parse_index_csv(MONTHLY_SAMPLE_CSV)
    # max_contracts_per_month=5.0 < contracts=10.0 is clamped up to at least 10.0
    config = ContractData(
        contracts=10.0,
        max_contracts_per_month=5.0,
        credit=0.25,
        monthly_delta=0.10,
        contract_cost=500.0,
        fail_percent_loss=0.25,
    )
    summary = run_monthly_analysis(rows, config)

    # Month 3 reaches floor(5500/500)=11 -> capped at 10 (not 5); Month 4 scales down to 9 due to available funds
    assert summary.balance == 975.0
    assert summary.failed == 1250.0
    assert summary.win_loss == -275.0


def test_run_monthly_analysis_fixed_contracts_when_compound_disabled():
    rows = parse_index_csv(MONTHLY_SAMPLE_CSV)
    # Compound Gains disabled ignores max_contracts_per_month and keeps Starting Contracts every month
    config = ContractData(
        contracts=10.0,
        max_contracts_per_month=50.0,
        credit=0.25,
        monthly_delta=0.10,
        contract_cost=500.0,
        fail_percent_loss=0.25,
        compound_gains=False,
    )
    summary = run_monthly_analysis(rows, config)

    assert summary.total_trades == 4
    assert summary.total_failed == 1
    assert summary.balance == 1000.0
    assert summary.failed == 1250.0
    assert summary.win_loss == -250.0
    assert summary.years == 2
    assert summary.yearly_win_loss == -125.0
    assert [(y.year, y.win_loss) for y in summary.yearly_results] == [
        ("2024", 250.0),
        ("2025", -500.0),
    ]


def test_run_monthly_analysis_stops_trading_when_equity_below_contract_cost():
    rows = parse_index_csv(MONTHLY_SAMPLE_CSV)
    # Starting equity: 1 * 500 = 500.
    # Trade 1 (Nov): 1 contract, +25 -> 525
    # Trade 2 (Jan): 1 contract, +25 -> 550
    # Trade 3 (Feb): 1 contract, +25 - 500 = -475 -> equity=75 (< 500)
    # Trade 4 (Mar): skipped because equity 75 < 500
    config = ContractData(
        contracts=1.0,
        credit=0.25,
        monthly_delta=0.10,
        contract_cost=500.0,
        fail_percent_loss=1.0,
        compound_gains=True,
    )
    summary = run_monthly_analysis(rows, config)

    assert summary.total_trades == 3
    assert summary.total_failed == 1
    assert summary.balance == 75.0
    assert summary.failed == 500.0
    assert summary.win_loss == -425.0


def test_run_monthly_analysis_fail_threshold_increases_over_time():
    # Entry on 2025-01-17 (open=100, monthly_delta=0.10 -> otm=90.0), exit on 2025-02-21 (idx 3, total_days=3).
    # Day 0 (idx 0): fail_otm = 90 + 100*0.10*(0/3) = 90.0 -> low=92.0 PASSES
    # Day 1 (idx 1): fail_otm = 90 + 100*0.10*(1/3) = 93.333 -> low=94.0 PASSES
    # Day 2 (idx 2): fail_otm = 90 + 100*0.10*(2/3) = 96.667 -> low=94.0 FAILS
    rows = [
        IndexData(date=date(2025, 1, 17), open=100.0, high=101.0, low=92.0, close=95.0),
        IndexData(date=date(2025, 1, 24), open=95.0, high=96.0, low=94.0, close=94.5),
        IndexData(date=date(2025, 2, 10), open=94.5, high=95.0, low=94.0, close=94.2),
        IndexData(date=date(2025, 2, 21), open=94.2, high=96.0, low=94.0, close=95.0),
    ]
    config = ContractData(
        contracts=10.0,
        monthly_delta=0.10,
    )
    summary = run_monthly_analysis(rows, config)

    assert summary.total_trades == 1
    assert summary.total_failed == 1
    assert summary.trade_results[0].fail_date == date(2025, 2, 10)
    assert summary.trade_results[0].strike == 90.0
    assert summary.trade_results[0].fail == 94.0


def test_cli_execution_monthly_default(tmp_path: Path, capsys):
    csv_file = tmp_path / "monthly.csv"
    csv_file.write_text(MONTHLY_SAMPLE_CSV, encoding="utf-8")

    exit_code = main([str(csv_file)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Total Trades / Fails: 4 / 1" in captured.out
    assert "Gains: 975.00" in captured.out
    assert "2025-02-21" in captured.out


def test_cli_execution_no_compound_gains(tmp_path: Path, capsys):
    csv_file = tmp_path / "monthly.csv"
    csv_file.write_text(MONTHLY_SAMPLE_CSV, encoding="utf-8")

    exit_code = main(["--no-compound-gains", str(csv_file)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Total Trades / Fails: 4 / 1" in captured.out
    assert "Gains: 1,000.00" in captured.out


def test_cli_execution_max_contracts_per_month(tmp_path: Path, capsys):
    csv_file = tmp_path / "monthly.csv"
    csv_file.write_text(MONTHLY_SAMPLE_CSV, encoding="utf-8")

    exit_code = main(["--credit", "1.0", "--max-contracts-per-month", "11", str(csv_file)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Total Trades / Fails: 4 / 1" in captured.out
    assert "Gains: 4,300.00" in captured.out
