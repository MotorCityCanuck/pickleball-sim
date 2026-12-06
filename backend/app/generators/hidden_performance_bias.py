"""Hidden effective-rating adjustment helpers for match generation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import math
import random
from typing import Any, Mapping


ZERO = Decimal("0")


@dataclass(frozen=True)
class HiddenTeamAdjustmentBreakdown:
    """Factor-level hidden adjustment details for one team."""

    age: Decimal
    fatigue: Decimal
    regional_strength: Decimal
    partnership_affinity: Decimal
    experience: Decimal
    total_before_cap: Decimal
    total: Decimal

    @property
    def factor_adjustments(self) -> dict[str, Decimal]:
        """Return factor adjustments by stable debug key."""
        return {
            "age": self.age,
            "fatigue": self.fatigue,
            "regional_strength": self.regional_strength,
            "partnership_affinity": self.partnership_affinity,
            "experience": self.experience,
        }


def clamp(value: Decimal, min_value: Decimal, max_value: Decimal) -> Decimal:
    """Clamp a Decimal value to an inclusive range."""
    return max(min_value, min(max_value, value))


def compute_hidden_team_adjustment(
    team: Any,
    opponent: Any,
    match_context: Mapping[str, Any],
    config: Any,
    rng: random.Random | None = None,
) -> Decimal:
    """Return the total hidden rating-point adjustment for one team."""
    return compute_hidden_team_adjustment_breakdown(
        team,
        opponent,
        match_context,
        config,
        rng,
    ).total


def compute_hidden_team_adjustment_breakdown(
    team: Any,
    opponent: Any,
    match_context: Mapping[str, Any],
    config: Any,
    rng: random.Random | None = None,
) -> HiddenTeamAdjustmentBreakdown:
    """Return factor-level hidden rating-point adjustments for one team."""
    del rng
    if not config.enabled:
        return HiddenTeamAdjustmentBreakdown(
            age=ZERO,
            fatigue=ZERO,
            regional_strength=ZERO,
            partnership_affinity=ZERO,
            experience=ZERO,
            total_before_cap=ZERO,
            total=ZERO,
        )

    expected_competitiveness = _expected_competitiveness(match_context)
    age = compute_age_adjustment(
        team,
        opponent,
        config.age_advantage,
        expected_competitiveness=expected_competitiveness,
    )
    fatigue = compute_fatigue_adjustment(team, match_context, config.fatigue)
    regional_strength = compute_region_strength_adjustment(
        team,
        opponent,
        config.regional_strength,
    )
    partnership_affinity = compute_partnership_affinity_adjustment(
        team,
        match_context,
        config.partnership_affinity,
    )
    experience = compute_experience_adjustment(
        team,
        opponent,
        match_context,
        config.experience,
        expected_competitiveness=expected_competitiveness,
    )
    total_before_cap = (
        age + fatigue + regional_strength + partnership_affinity + experience
    )
    cap = _decimal(config.total_max_rating_points)
    return HiddenTeamAdjustmentBreakdown(
        age=age,
        fatigue=fatigue,
        regional_strength=regional_strength,
        partnership_affinity=partnership_affinity,
        experience=experience,
        total_before_cap=total_before_cap,
        total=clamp(total_before_cap, -cap, cap),
    )


def compute_age_adjustment(
    team: Any,
    opponent: Any,
    config: Any,
    *,
    expected_competitiveness: Decimal | None = None,
) -> Decimal:
    """Return an age-gap adjustment where younger teams are favored."""
    if not config.enabled or team.avg_age is None or opponent.avg_age is None:
        return ZERO

    age_gap = _decimal(opponent.avg_age) - _decimal(team.avg_age)
    adjustment = age_gap * _decimal(config.points_per_year_gap)
    if _is_close_match(
        expected_competitiveness,
        config.close_match_competitiveness_threshold,
    ):
        adjustment *= _decimal(config.close_match_multiplier)

    cap = _decimal(config.max_rating_points)
    return clamp(adjustment, -cap, cap)


def compute_fatigue_adjustment(
    team: Any,
    match_context: Mapping[str, Any],
    config: Any,
) -> Decimal:
    """Return a workload penalty based on recent game volume."""
    if not config.enabled:
        return ZERO

    fatigue_override = getattr(team, "fatigue_override", None)
    if fatigue_override is not None:
        return fatigue_override

    last_match_dates = match_context.get("last_match_dates_by_team", {})
    last_match_date = (
        last_match_dates.get(getattr(team, "id", None))
        if isinstance(last_match_dates, Mapping)
        else None
    )
    return compute_workload_fatigue_adjustment(
        getattr(team, "recent_game_count", 0) or 0,
        match_date=match_context.get("match_date"),
        last_match_date=last_match_date,
        config=config,
    )


def compute_workload_fatigue_adjustment(
    recent_game_count: int,
    *,
    match_date: date | None,
    last_match_date: date | None,
    config: Any,
) -> Decimal:
    """Apply the recovery threshold and cap to one workload."""
    if (
        isinstance(match_date, date)
        and isinstance(last_match_date, date)
        and (match_date - last_match_date).days >= int(config.recovery_days_threshold)
    ):
        return ZERO

    penalty = clamp(
        _decimal(recent_game_count) * _decimal(config.points_per_recent_game),
        ZERO,
        _decimal(config.max_rating_penalty),
    )
    return -penalty


def compute_region_strength_adjustment(
    team: Any,
    opponent: Any,
    config: Any,
) -> Decimal:
    """Return a relative region-strength adjustment."""
    if not config.enabled:
        return ZERO

    team_strength = _region_strength(team, config)
    opponent_strength = _region_strength(opponent, config)
    cap = _decimal(config.max_rating_points)
    return clamp(team_strength - opponent_strength, -cap, cap)


def compute_partnership_affinity_adjustment(
    team: Any,
    match_context: Mapping[str, Any],
    config: Any,
) -> Decimal:
    """Return a doubles-partnership familiarity adjustment."""
    del match_context
    if not config.enabled:
        return ZERO

    adjustment = ZERO
    if _has_shared_club(team):
        adjustment += _decimal(config.same_club_bonus)

    prior_matches = int(getattr(team, "team_total_prior_matches", 0) or 0)
    if prior_matches >= int(config.matches_together_threshold_2):
        adjustment += _decimal(config.matches_together_bonus_2)
    elif prior_matches >= int(config.matches_together_threshold_1):
        adjustment += _decimal(config.matches_together_bonus_1)
    elif prior_matches == 0:
        adjustment += _decimal(config.new_team_penalty)

    recent_pair_counts = getattr(team, "recent_pair_counts", {}) or {}
    recent_pair_match_count = sum(int(value) for value in recent_pair_counts.values())
    if recent_pair_match_count > 0:
        adjustment += _decimal(config.recent_matches_bonus)

    cap = _decimal(config.max_rating_points)
    return clamp(adjustment, -cap, cap)


def compute_experience_adjustment(
    team: Any,
    opponent: Any,
    match_context: Mapping[str, Any],
    config: Any,
    *,
    expected_competitiveness: Decimal | None = None,
) -> Decimal:
    """Return a log-scaled prior experience adjustment."""
    del opponent, match_context
    if not config.enabled:
        return ZERO

    prior_matches = max(0, int(getattr(team, "team_total_prior_matches", 0) or 0))
    adjustment = Decimal(str(math.log1p(prior_matches))) * _decimal(
        config.log_multiplier
    )
    if _is_close_match(
        expected_competitiveness,
        config.close_match_competitiveness_threshold,
    ):
        adjustment *= _decimal(config.close_match_multiplier)

    return clamp(adjustment, ZERO, _decimal(config.max_rating_points))


def _expected_competitiveness(match_context: Mapping[str, Any]) -> Decimal | None:
    value = match_context.get("expected_competitiveness")
    if value is None:
        return None
    return _decimal(value)


def _is_close_match(
    expected_competitiveness: Decimal | None,
    threshold: Decimal,
) -> bool:
    return (
        expected_competitiveness is not None
        and expected_competitiveness >= _decimal(threshold)
    )


def _region_strength(team: Any, config: Any) -> Decimal:
    regional_strength_override = getattr(team, "regional_strength_override", None)
    if regional_strength_override is not None:
        return regional_strength_override

    region_name = getattr(team, "region_name", None)
    if region_name is None:
        return ZERO
    value = config.strength_map.get(region_name)
    return ZERO if value is None else _decimal(value)


def _has_shared_club(team: Any) -> bool:
    # Tournament entries provide the result of intersecting active memberships.
    has_shared_club = getattr(team, "has_shared_club", None)
    if has_shared_club is not None:
        return has_shared_club

    primary_club_ids = getattr(team, "primary_club_ids", frozenset()) or frozenset()
    if len(primary_club_ids) == 1:
        return True

    club_ids = getattr(team, "club_ids", frozenset()) or frozenset()
    return len(club_ids) == 1


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))
