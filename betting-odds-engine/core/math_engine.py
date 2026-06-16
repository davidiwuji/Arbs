# core/math_engine.py
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import NamedTuple

from loguru import logger


# ---------------------------------------------------------------------------
# Type aliases
# ---------------------------------------------------------------------------
BookmakerName = str
OutcomeName = str  # e.g. "home", "draw", "away"


class ArbitrageResult(NamedTuple):
    is_arbitrage: bool
    margin_percent: Decimal          # negative means surebet
    roi_percent: Decimal             # return on investment if arb exists
    total_implied_prob: Decimal
    stake_distribution: dict[str, dict[str, Decimal]]  # bookie -> outcome -> stake
    best_odds: dict[str, tuple[str, Decimal]]           # outcome -> (bookie, odd)


# ---------------------------------------------------------------------------
# Odds Conversion
# ---------------------------------------------------------------------------

def decimal_to_american(decimal_odd: Decimal) -> str:
    """
    Convert decimal odds to American (moneyline) format.

    Rules:
      - decimal >= 2.0  → positive: (decimal - 1) * 100
      - decimal < 2.0   → negative: -100 / (decimal - 1)
    """
    if decimal_odd <= Decimal("1"):
        raise ValueError(f"Decimal odd must be > 1, got {decimal_odd}")

    if decimal_odd >= Decimal("2"):
        american = (decimal_odd - Decimal("1")) * Decimal("100")
        return f"+{int(american.to_integral_value(ROUND_HALF_UP))}"
    else:
        american = Decimal("-100") / (decimal_odd - Decimal("1"))
        return str(int(american.to_integral_value(ROUND_HALF_UP)))


def american_to_decimal(american: str) -> Decimal:
    """
    Convert American (moneyline) odds string to decimal odds.

    Rules:
      - positive (+150) → (american / 100) + 1
      - negative (-200) → (100 / abs(american)) + 1
    """
    american = american.strip()
    try:
        value = Decimal(american.lstrip("+"))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid American odds string: '{american}'") from exc

    if value == Decimal("0"):
        raise ValueError("American odds cannot be zero")

    if value > 0:
        return (value / Decimal("100")) + Decimal("1")
    else:
        return (Decimal("100") / abs(value)) + Decimal("1")


# ---------------------------------------------------------------------------
# Implied Probability
# ---------------------------------------------------------------------------

def calculate_implied_prob(decimal_odd: Decimal) -> Decimal:
    """
    Convert decimal odds to implied probability.
    Formula: 1 / decimal_odd
    """
    if decimal_odd <= Decimal("1"):
        raise ValueError(f"Decimal odd must be > 1, got {decimal_odd}")
    return (Decimal("1") / decimal_odd).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Margin (Overround / Vig)
# ---------------------------------------------------------------------------

def calculate_margin(outcomes: list[Decimal]) -> Decimal:
    """
    Calculate bookmaker margin (overround) as a percentage.
    Formula: (Σ(1/odd) - 1) * 100

    Positive → bookmaker edge (normal)
    Negative → theoretical arbitrage opportunity
    """
    if len(outcomes) < 2:
        raise ValueError("Need at least 2 outcomes to calculate margin")

    for odd in outcomes:
        if odd <= Decimal("1"):
            raise ValueError(f"All odds must be > 1, got {odd}")

    total_implied = sum(Decimal("1") / odd for odd in outcomes)
    margin = (total_implied - Decimal("1")) * Decimal("100")
    return margin.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Arbitrage Detection
# ---------------------------------------------------------------------------

def detect_arbitrage(
    bookmaker_odds: dict[BookmakerName, dict[OutcomeName, Decimal]],
    bankroll: Decimal = Decimal("100000"),  # NGN
) -> ArbitrageResult:
    """
    Detect arbitrage (surebet) across multiple bookmakers.

    Args:
        bookmaker_odds: {bookie_name: {outcome: decimal_odd}}
                        e.g. {"Bet9ja": {"home": 2.1, "draw": 3.4, "away": 3.8},
                               "SportyBet": {"home": 2.0, "draw": 3.5, "away": 4.0}}
        bankroll: Total amount to distribute across bets (NGN)

    Returns:
        ArbitrageResult with full stake distribution and ROI.
    """
    # 1. Find the best available odd for each outcome across all bookies
    all_outcomes: set[str] = set()
    for odds_map in bookmaker_odds.values():
        all_outcomes.update(odds_map.keys())

    best_odds: dict[OutcomeName, tuple[BookmakerName, Decimal]] = {}
    for outcome in all_outcomes:
        best_odd: Decimal | None = None
        best_bookie: str | None = None
        for bookie, odds_map in bookmaker_odds.items():
            if outcome in odds_map and odds_map[outcome] > Decimal("1"):
                if best_odd is None or odds_map[outcome] > best_odd:
                    best_odd = odds_map[outcome]
                    best_bookie = bookie
        if best_odd is not None and best_bookie is not None:
            best_odds[outcome] = (best_bookie, best_odd)

    if not best_odds:
        raise ValueError("No valid odds found in bookmaker_odds input")

    # 2. Calculate total implied probability using best odds
    total_implied = sum(
        Decimal("1") / odd for _, odd in best_odds.values()
    )
    margin = (total_implied - Decimal("1")) * Decimal("100")
    is_arb = total_implied < Decimal("1")

    # 3. ROI = (1 / total_implied - 1) * 100  — only meaningful if is_arb
    roi = ((Decimal("1") / total_implied) - Decimal("1")) * Decimal("100")
    roi = roi.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    # 4. Stake distribution for risk-free arb
    # Optimal stake per outcome = bankroll * (1/outcome_odd) / total_implied
    stake_distribution: dict[BookmakerName, dict[OutcomeName, Decimal]] = {}
    if is_arb:
        for outcome, (bookie, odd) in best_odds.items():
            stake = (bankroll * (Decimal("1") / odd) / total_implied).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if bookie not in stake_distribution:
                stake_distribution[bookie] = {}
            stake_distribution[bookie][outcome] = stake

        logger.info(
            "Arbitrage detected",
            total_implied=str(total_implied),
            roi_percent=str(roi),
            bankroll_ngn=str(bankroll),
            stakes=stake_distribution,
        )

    return ArbitrageResult(
        is_arbitrage=is_arb,
        margin_percent=margin.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
        roi_percent=roi,
        total_implied_prob=total_implied.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP),
        stake_distribution=stake_distribution,
        best_odds={k: (v[0], v[1]) for k, v in best_odds.items()},
    )


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def safe_decimal(value: str | float | int) -> Decimal:
    """Convert a raw value to Decimal safely. Raises ValueError on failure."""
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Cannot convert {value!r} to Decimal") from exc
