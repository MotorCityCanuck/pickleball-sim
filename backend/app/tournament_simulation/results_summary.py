"""Standing calculation and tie-break ordering for round-robin results."""
from __future__ import annotations

from dataclasses import dataclass

from .dtos import TeamStanding, TournamentMatchResult, TournamentTeamEntry


@dataclass
class _MutableStanding:
    team: TournamentTeamEntry
    match_wins: int = 0
    match_losses: int = 0
    games_won: int = 0
    games_lost: int = 0
    points_for: int = 0
    points_against: int = 0

    @property
    def game_differential(self) -> int:
        return self.games_won - self.games_lost

    @property
    def point_differential(self) -> int:
        return self.points_for - self.points_against


def summarize_standings(
    *,
    entries: tuple[TournamentTeamEntry, ...],
    matches: tuple[TournamentMatchResult, ...],
) -> tuple[TeamStanding, ...]:
    """Return sporting standings using standard competition ranks."""
    mutable = {entry.id: _MutableStanding(team=entry) for entry in entries}
    for match in matches:
        team_one = mutable[match.team_one_id]
        team_two = mutable[match.team_two_id]

        if match.winning_team_id == match.team_one_id:
            team_one.match_wins += 1
            team_two.match_losses += 1
        else:
            team_two.match_wins += 1
            team_one.match_losses += 1

        team_one.games_won += match.team_one_games_won
        team_one.games_lost += match.team_two_games_won
        team_two.games_won += match.team_two_games_won
        team_two.games_lost += match.team_one_games_won
        team_one.points_for += match.team_one_points
        team_one.points_against += match.team_two_points
        team_two.points_for += match.team_two_points
        team_two.points_against += match.team_one_points

    standings = []
    rank = 1
    for tied in _rank_groups(tuple(mutable.values()), matches):
        standings.extend(_to_standing(rank=rank, mutable=standing) for standing in tied)
        rank += len(tied)
    return tuple(standings)


def _rank_groups(
    standings: tuple[_MutableStanding, ...],
    matches: tuple[TournamentMatchResult, ...],
) -> tuple[tuple[_MutableStanding, ...], ...]:
    buckets: dict[int, list[_MutableStanding]] = {}
    for standing in standings:
        buckets.setdefault(standing.match_wins, []).append(standing)

    return tuple(
        tied
        for match_wins in sorted(buckets, reverse=True)
        for tied in _break_tie(tuple(buckets[match_wins]), matches)
    )


def _break_tie(
    tied: tuple[_MutableStanding, ...],
    matches: tuple[TournamentMatchResult, ...],
) -> tuple[tuple[_MutableStanding, ...], ...]:
    if len(tied) == 1:
        return (tied,)

    head_to_head_wins = {standing.team.id: 0 for standing in tied}
    tied_matches = []
    for match in matches:
        if match.team_one_id in head_to_head_wins and match.team_two_id in head_to_head_wins:
            head_to_head_wins[match.winning_team_id] += 1
            tied_matches.append(match)

    criteria = (
        lambda standing: head_to_head_wins[standing.team.id],
        lambda standing: standing.game_differential,
        lambda standing: standing.point_differential,
    )
    for criterion in criteria:
        buckets: dict[int, list[_MutableStanding]] = {}
        for standing in tied:
            buckets.setdefault(criterion(standing), []).append(standing)
        if len(buckets) > 1:
            # Restart head-to-head within each smaller bucket. Never recurse on an unchanged group.
            subgroup_matches = tuple(tied_matches)
            return tuple(
                subgroup
                for value in sorted(buckets, reverse=True)
                for subgroup in _break_tie(tuple(buckets[value]), subgroup_matches)
            )

    return (tuple(sorted(tied, key=lambda standing: standing.team.id)),)


def _to_standing(*, rank: int, mutable: _MutableStanding) -> TeamStanding:
    return TeamStanding(
        team_id=mutable.team.id,
        rank=rank,
        match_wins=mutable.match_wins,
        match_losses=mutable.match_losses,
        games_won=mutable.games_won,
        games_lost=mutable.games_lost,
        points_for=mutable.points_for,
        points_against=mutable.points_against,
        game_differential=mutable.game_differential,
        point_differential=mutable.point_differential,
        selected_by_group_ids=mutable.team.selected_by_group_ids,
    )
