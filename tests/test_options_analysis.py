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


def test_run_monthly_analysis_detects_fail_and_computes_totals():
    rows = parse_index_csv(MONTHLY_SAMPLE_CSV)
    # Monthly trade indices: [0, 2, 4, 5, 6] -> 4 trades:
    # 1. Nov 14 2024 (open=98) -> Jan 17 2025: OTM=88.2, lows >= 97 -> PASS
    # 2. Jan 17 2025 (open=100) -> Feb 21 2025: OTM=90.0, lows >= 98 -> PASS
    # 3. Feb 21 2025 (open=105, low=88) -> Mar 21 2025: OTM=94.5, fail_otm=96.6, low=88 <= 96.6 -> FAIL
    # 4. Mar 21 2025 (open=90) -> Apr 17 2025: OTM=81.0, low=89 -> PASS
    config = ContractData(
        contracts=10.0,
        credit=0.25,
        monthly_delta=0.10,
        contract_cost=500.0,
        fail_percent_loss=0.25,
        max_fail_delta=0.02,
        min_fail_delta=0.008,
    )
    summary = run_monthly_analysis(rows, config)

    assert summary.total_trades == 4
    assert summary.total_failed == 1
    assert summary.balance == 4 * 250.0  # 1000.0
    assert summary.failed == 1250.0
    assert summary.win_loss == -250.0
    assert summary.years == 2
    assert summary.yearly_win_loss == -125.0
    assert len(summary.trade_results) == 1
    assert summary.trade_results[0].fail_date == date(2025, 2, 21)
    assert round(summary.trade_results[0].strike, 2) == 94.50
    assert summary.trade_results[0].fail == 88.0
    assert [(y.year, y.win_loss) for y in summary.yearly_results] == [
        ("2024", 250.0),
        ("2025", -500.0),
    ]


def test_cli_execution_monthly_default(tmp_path: Path, capsys):
    csv_file = tmp_path / "monthly.csv"
    csv_file.write_text(MONTHLY_SAMPLE_CSV, encoding="utf-8")

    exit_code = main([str(csv_file)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Total Trades / Fails: 4 / 1" in captured.out
    assert "2025-02-21" in captured.out
