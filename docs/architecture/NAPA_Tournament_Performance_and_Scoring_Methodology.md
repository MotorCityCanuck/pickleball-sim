# NAPA Tournament Performance and Scoring Methodology

**EDU-01/02 · Graduate Data Science Strategy and Leadership · Instructor reference for slide preparation**

**Verified implementation:** application checkpoint `3c89d07b3256f85b9f7863b57ba6d7bc75a78fa3`. **Effective classroom configuration:** saved event **9**, official run **19**, tournament date **January 1, 2026**, source generation run **108**, completed source batch **1163**, and student dataset release **173**. Database evidence came from explicit read-only transactions on the isolated `pickleball_test` database, cluster `7715538344500641830`, through the established test environment. No tournament was executed for this document.

The teaching distinction is between a **published rating**, a **modelled win probability**, a **realized result**, and a **competition rank**. Each answers a different question. A strong rating affects the forecast, a game draw determines a result, and published tournament rules determine the standings. The two ties in run 19 make that distinction concrete.

## 1. From synthetic population to observable history

The generator creates synthetic people in regional populations. Seeded draws and weighted inputs produce geography, names, birth dates, gender, handedness, registration, club associations, and activity status. Monthly batches extend the population and its history. Teams and eligible pairings generate matches with individual game scores, and later stages use those scores to update observed ratings. These are synthetic observation records, so they can support a realistic classroom analysis without constituting evidence about real players or calibration on real pickleball.

| Quantity | Implemented meaning in generation run 108 |
|---|---|
| Initial hidden skill seed | At player creation, draw a Normal value with mean 1,500 and standard deviation 275, subtract 100, clamp to 500–3,500, and round half-up to four decimal places. The field is `players.initial_skill_seed`. Its source references show initialization and export exclusion, with no evolving latent-ability state or outcome-calculation read path. |
| Initial observed rating | A separate seeded stream uses `seed_value × 1,000,003 + batch_id × 10,007 + player_sequence`. With probability 0.003 it draws uniformly from 4,000–4,500. Otherwise it draws from a Normal distribution with mean 1,500 and standard deviation 200, clamped to 0–5,000. Ratings are stored to three decimals. The rating-history row carries the sampled value. Registration metadata separately records the configured mean as `initial_rating_value`. |
| Evolving observed rating | For each player's historical match, compute the team's mean actual point share across games and its mean stored expected share. The latter comes from the rating-derived probability fed to the game engine. Update the player by `round₃(K × (actual share − expected share))`, then clamp and round the resulting rating to 0–5,000 and three decimals. The two teammates share the team error term but can have different K values. The opponent's shares are complements. |
| Rating sensitivity | K is **16** for a pre-update rating of at least 4,000. Otherwise K is **48** before 10 counted matches and **24** thereafter. The updater writes `match_update` rating-history rows and an audit log. |
| Confidence and volatility | The initial confidence is **0.100**. The historical update rule adds the configured per-match increment up to 1, leaving missing confidence missing. Run 108's increment is **0**. The initial rating row also stores volatility **1.000**, and the cited rating update does not calculate a dynamic volatility adjustment. Neither field weights the tournament player average or changes its game probabilities. |

The historical generator selects match types and opponents subject to matchmaking and participation rules. It uses observed ratings at its batch boundary, including `rating_date <= batch_month` for active-team rating selection, and can use existing competitive teams and ad hoc pairings. Its workload builders use prior history and actual date windows, including a 14-day game window at the batch boundary under run 108's settings. Historical outcomes use the shared hidden-bias and game helpers. The historical match resolver can break a tied game count using total points, then the expected win probability, then a deterministic team identifier. Historical results feed the rating update stage.

The classroom tournament freezes observed ratings and histories at its own snapshot boundary, uses only verified submitted teams, and gives each distinct team in a combined division one match against each opponent. It does not update player ratings, club affiliations, or activity during or after the tournament. Its current recent-activity inputs also differ from those used in monthly generation, as detailed below. The student export exposes observable fields such as rating, confidence, geography, demographics, and match history. The player projection explicitly excludes `initial_skill_seed`. Treat the hidden weights in this instructor reference as implementation disclosure. The original design contemplated students inferring contextual effects from observable history.

Sources at the checkpoint: [player generation](../../backend/app/generators/players.py), [historical rating updates](../../backend/app/generators/ratings.py), [monthly matchmaking and workload](../../backend/app/generators/matches.py), [student projection](../../backend/app/exports/student_dataset/projection.py), and [original tournament design](NAPA_Monte_Carlo_Tournament_Architecture_v2.md).

## 2. What determines tournament team strength?

### Observed-rating snapshot

For each eligible team, the loader validates the saved country and division, the applicable generation run and team lifecycle, and the two active roster members. Both members need a qualifying observed rating. For each player, it selects the latest `player_rating_history.rating_value` from the selected generation run and a batch sequence no greater than the selected batch. The rating date must be strictly less than the earlier of the tournament date and the first calendar day after the source batch month. On the same rating date, the higher rating-history row ID wins. The query does not filter on `rating_type`. If the latest month has no rating for a player, an older eligible row can supply it. With no eligible rating row, validation fails.

For run 108, batch 1163, the effective upper boundary is **January 1, 2026, exclusive**. December 31 qualifies, and January 1 does not. Each team's base strength is the equally weighted arithmetic mean of the two players' observed ratings. It is neither confidence-weighted nor rescaled to an alternative rating system. Squad chemistry, a separate hidden player ability, player volatility, momentum, venue advantage, geography beyond the implemented region map, and any within-event changes in fatigue are absent from this tournament calculation.

### Consolidated factor and weighting table

The table uses rating points throughout. Let `N` be the historical count of matches in which the exact unordered pair appeared together on one side. Let `G` be the number of games in those matches. The tournament counts both from the selected run, no later than the source batch sequence, and before the effective cutoff. A pair keeps its history across source team IDs. Age uses each player's completed years at the tournament date and the team mean rounded half-up to two decimals. The closeness multiplier uses the **visible** pre-adjustment probability, with `C = round₃(1 − 2 × |p_visible − 0.5|)`. A close match is `C >= 0.750`. Here and below, `roundₙ` denotes rounding to n decimals, half-up unless specified.

| Factor and configuration key under `hidden_performance_bias` | Calculation, normalization and limits | Effective classroom behaviour |
|---|---|---|
| Age · `age_advantage` | `1.25 × (opponent mean age − own mean age)`. Multiply by **1.5** in a close match, then clamp to **±35**. Missing either mean gives zero. | Active on all 60 team-sides in run 19. This is a linear younger-team advantage, not an age curve or proof of a causal effect. |
| Regional competitiveness · `regional_strength` | Look up each team's first roster member's exact `region_name`. Missing keys get zero. Take own lookup value minus opponent lookup value and clamp to **±20**. The map is Texas **+10**, Arizona **+8**, Florida **+15**, Ontario **+4**, Developing Region **−8**, Southern California **+18**. | **Zero on all 60 team-sides.** The actual strings are metro or census-area labels such as `Phoenix-Mesa-Chandler` and `Toronto (CMA), Ontario`. There is no state/province or substring mapping. |
| Shared club · `partnership_affinity.same_club_bonus` | **+5** if the union of both players' primary club IDs has exactly one ID, or the union of all their club IDs has exactly one ID. Memberships are selected as of the source batch month date, **December 1** here, using start-inclusive/end-exclusive membership dates. The combined affinity calculation is capped below. | Awarded to **13 of 15 teams**. The union-cardinality rule is not an intersection test. Teams **42** and **715** got the bonus despite no common club in the selected memberships. |
| Prior partnership · `partnership_affinity` | An exclusive step schedule gives **−10** at `N=0`, **0** at 1–9, **+8** at 10–24, or **+12** at 25 or more. Add the shared-club and recent-pair bonuses and clamp the combined affinity result to **±25**. | Run 19 had **23–74** prior matches per team. All teams received a positive partnership tier. No new-team penalty applied. |
| Recent pair play · `partnership_affinity.recent_matches_bonus` | **+5** if the sum of `recent_pair_counts` is greater than zero. Included in the **±25** affinity cap. The tournament passes cumulative `N` into this field, so the effective test is whether the pair has **ever** played together in scope. | Every team received **+5**. It did not distinguish genuinely recent partnerships in this field. |
| Fatigue · `fatigue` | `−clamp(2 × G, 0, 25)`. The helper would return zero if the last match date supplied through context were at least **3 days** before the match. The saved window is **14 days**. | The tournament supplies cumulative pair games, **46–141** here, without a rolling window or a date map for recovery. It applied **−25 to every team-side**. That common penalty cancelled out of every rating difference here, since the overall cap did not bind. It can matter if teams have different penalties or if a total cap binds. |
| Experience · `experience` | `2 × ln(1 + max(N, 0))`. Multiply by **1.25** when `C >= 0.750`, then clamp to **0–15**. This is absolute pair experience, regardless of the opponent's count. | Active on all 60 team-sides. The same cumulative partnership count also feeds the step schedule, so the model gives two types of credit to partnership experience. |
| Total and other inputs · `total_max_rating_points` | Add age, fatigue, region, combined affinity, and experience. Clamp each team's total to **±50** and add it to the base rating. Bias disabled means no contextual adjustment. The bias routine ignores its RNG parameter. | Bias enabled. The 50-point total cap did not bind in run 19. Independent form-level confidence or volatility weights, player-level recent workload, and per-match hidden rating noise contributed zero because this path does not use them. |

A team can receive a nonzero adjustment without gaining a **relative** advantage. Equal adjustments cancel in the rating difference. For example, the audited common fatigue penalty in run 19 had no effect on its probabilities. I recalculated the deterministic visible and adjusted probabilities using the saved roster and configuration and matched all **30** persisted match probability pairs. No game outcomes were regenerated. The report's effectiveness counts refer to this fixture, not all possible submissions.

Sources: [snapshot and roster loading](../../backend/app/tournament_simulation/team_loader.py) (`_build_validation_context`, `_latest_ratings_by_player`, `_team_activity_counts_by_pair`, `_club_ids_for_players`), [hidden adjustment formulas](../../backend/app/generators/hidden_performance_bias.py), and [tournament match policy](../../backend/app/tournament_simulation/match_simulator.py).

## 3. Effective classroom configuration

The read-only comparison used full JSON equality. **Event 9's saved `config_snapshot` equals active profile `default`, version 109 (database row 107)**. **Run 19's snapshot also equals the event snapshot.** This equality is specific to these records. Executions resolve settings from the saved event snapshot, and editing the active profile is not a retroactive change to that snapshot. The recorded run snapshot supplies audit evidence of the saved configuration.

| Setting | Effective value or implemented policy |
|---|---|
| Hidden bias | Enabled, with debug disabled and all five factor switches enabled. All weights, thresholds, maps and caps appear in Section 2. The current tournament call honors the flag. An older forced-on helper and a stale docstring exist in the shared probability module, while `simulate_tournament_match` passes the actual `enabled` value to the shared calculation. |
| Rating and probability | Observed-rating arithmetic mean. Elo divisor **400**, a code constant. Visible and final probabilities rounded to four decimals. No configurable prior or probability calibration is applied. |
| Per-game randomness · `games_and_scores` | `upset_probability_boost=0.15`, an additive uniform perturbation spanning approximately **−0.075 to +0.075**. Clamp each game probability to **0.05–0.95**. `score_noise_std_dev=1.5` resolves to a **uniform integer score spread of ±2**, despite the setting name. |
| Format · `games_and_scores` | Tournament **3 games**, target **11**, win by two enabled and extension rate **0.10**. The snapshot also stores recreational **1** and league **2** games, which are not the tournament setting. |
| Division ranking | Fixed code order documented in Section 6. There is no configurable ranking hierarchy in this snapshot. |
| Group scoring · `tournament_scoring` | Champion **10**, runner-up **6**, match win **1**. Top-four **3** is stored, with `top_four_points_enabled=false`, so it contributed **0**. |
| Run control | Official run 19 uses seed **5**, one realization. Iteration count and seed are run inputs, separate from the scoring and bias weights. |

Sources: [snapshot and config resolution](../../backend/app/tournament_simulation/service.py) (`_simulation_config`, `_scoring_config`), [game settings parser](../../backend/app/generators/matches.py) (`MatchGenerationConfig`, `HiddenPerformanceBiasConfig`), and the database fields `configuration_profile_versions.config_payload`, `tournament_events.config_snapshot`, and `tournament_simulation_runs.config_snapshot`.

## 4. Elo probability and a complete worked example

For team A and team B, the rating-derived probability for A is:

```text
P(A) = round₄(1 / (1 + 10^((rating_B − rating_A) / 400)))
```

The **difference** matters. Adding 100 to both ratings leaves the probability unchanged. A 400-point advantage gives the higher-rated team 10-to-1 odds, or approximately 90.91%, before game noise and clamping. These are inputs to individual games, so the displayed Elo-based probability is not by itself the probability of winning a three-game match.

| A's rating advantage | Unadjusted probability for A |
|---:|---:|
| 0 | 50.00% |
| 50 | 57.15% |
| 100 | 64.01% |
| 200 | 75.97% |
| 300 | 84.90% |
| 400 | 90.91% |
| 600 | 96.93% |
| 800 | 99.01% |

**Exact sequence.** First compute visible Elo probability and closeness from the base ratings. Use that visible closeness for age and experience multipliers. Add each team's contextual adjustments after applying factor caps and the total cap. Recompute Elo from the adjusted ratings. For each game independently, draw a uniform `u`, add `(u − 0.5) × 0.15` to that match's adjusted Elo value, clamp to `[0.05, 0.95]`, and round to four decimals. Draw a fresh uniform `v`. A wins that game if `v < q_game`. Generate scores for the winner and loser using the game probability and separate score draws. The unadjusted and adjusted Elo values are rounded but not clamped to the game bounds. Context is deterministic given the input and is calculated once per match.

### Illustrative inputs, not an observed match

- A's players are rated **1,700 and 1,600**, so its base is **1,650**. B's players are rated **1,640 and 1,560**, so its base is **1,600**. Visible Elo is **0.5715**, and closeness is **0.857**, above the close-match threshold.
- The mean ages are **32** and **40**. Neither region name matches the map. A meets the code's club rule, B does not. A has **12 matches and 18 games** together, B **4 matches and 6 games**. No recovery context is supplied.
- **A:** age +15, fatigue −25, region 0, affinity +18 (5 club + 8 tier + 5 prior-play bonus), and experience `2.5 ln(13) ≈ 6.4124`. Total **+14.4124**. Effective rating **1,664.4124**.
- **B:** age −15, fatigue −12, region 0, affinity +5 (prior-play bonus only), and experience `2.5 ln(5) ≈ 4.0236`. Total **−17.9764**. Effective rating **1,582.0236**.
- Adjusted rating difference **82.3888**, so A's adjusted Elo probability is **0.6164**. Neither total cap binds. Here are consistent illustrative game draws and scores.

| Game | Uniform noise draw | A's game probability | Winner draw | Winner | Score A–B |
|---|---:|---:|---:|---|---:|
| 1 | 0.60 | 0.6314 | 0.30 | A | 11–7 |
| 2 | 0.20 | 0.5714 | 0.90 | B | 10–12 |
| 3 | 0.50 | 0.6164 | 0.55 | A | 11–5 |

Games 1 and 3 use the standard score branch and integer score offsets of +1 and −1 from a rounded loser center of 6. Game 2 uses the extension branch and zero extra pairs after 10–10. A wins the match **2–1**. Its points for and against are **32 and 24**. These are hand-selected draws to demonstrate the arithmetic rather than output from rerunning the simulator.

Sources: [Elo and contextual probability](../../backend/app/generators/match_outcome_probabilities.py) and [game draws and score generation](../../backend/app/generators/games.py).

## 5. From a game to a round robin

Once a game's winner is chosen, the score generator sets `C_game = 1 − 2 × |q_game − 0.5|`. With target 11, the standard branch sets the winner to 11 and the loser's score to the rounded center `1.65 + (9 − 1.65) × C_game²`, adds the uniform integer offset from −2 to +2, and clamps to 0–9. In general the maximum loser score is `max(0, target − 2)`, and the lower center anchor is the smaller of that maximum and 15% of target.

With win-by-two extensions enabled, a separate 10% draw selects the extension branch. The loser starts at target − 1 and the winner finishes two points ahead. Up to four extra tied-score pairs can advance both scores. The first continuation probability is `0.15 + 0.35 × C_game`. Multiply it by 0.55 after each extra pair. At target 11 this branch produces scores from 12–10 through 16–14. The standard branch also always keeps a two-point margin, even when the extension switch is off. The audit field `score_noise_factor` is a separately drawn bounded marker, not the integer offset used to generate the score.

The engine plays **all three games** even if a team wins the first two. The team with more game wins wins the tournament match. If an even game setting produces an equal game count, the tournament code's strict comparison selects **team two**, which is the higher-ID side in the standard pairing order. That is an implementation fallback rather than a sporting tie-break. It does not arise with the classroom's three games.

Each group selects one CA team and one US team in each of men's, women's and mixed doubles. Those six slots feed **three combined Canada–USA divisions**, unlike the original design's country-separated initial format. Each distinct team plays every other distinct team in its division once. Pairings are ordered by ascending numeric team ID with the lower ID as team one. A repeat recommendation becomes one competing entry with multiple credited groups. The fixture's 18 recommendations were 15 distinct teams across three divisions, five per division, yielding 10 matches per division, **30 matches and 90 games** in official run 19.

Sources: [round-robin pairings and shared-team resolution](../../backend/app/tournament_simulation/round_robin.py), [tournament match winner](../../backend/app/tournament_simulation/match_simulator.py), and [game score rules](../../backend/app/generators/games.py).

## 6. How division ranks are determined

The same ranking code applies to each combined division and to every Monte Carlo iteration.

1. **More match wins** ranks higher. Form a bucket of all teams with the same total number of match wins.
2. Within that bucket, rank by **more head-to-head wins against all teams in the bucket**. For a two-team bucket this is the direct result. For a larger bucket it is a mini-table. The code does not recursively create a new mini-table for a smaller subgroup left tied afterward.
3. Prefer **larger game differential**, total games won minus games lost across the full division.
4. Prefer **larger point differential**, total points scored minus points conceded across the full division.
5. Prefer the **lexicographically smaller SHA-256 hexadecimal digest** of the ASCII string `"<base seed>:<team ID>"`. This is a deterministic pseudo-random ordering keyed to the seed and ID, with no substantive sporting meaning. It does not consume a game RNG draw.
6. If even the token is identical, prefer **lower numeric team ID**.

Ranks are unique and positional. Rank 1 is division champion, rank 2 is runner-up, and ranks 1–3 count as top three for Monte Carlo. Losses, games won alone, or points scored alone are not additional tie-break criteria.

Source: [standings and tie-break implementation](../../backend/app/tournament_simulation/results_summary.py) (`summarize_standings`, `_rank_team_ids`, `_break_tie`, `_seeded_tiebreak_token`).

## 7. How the consulting group championship is scored

For each team's saved recommending groups, award all of that team's relevant points to **each** selecting group. Credit is not divided. Score is:

```text
team contribution = 10 × I(rank = 1)
                  +  6 × I(rank = 2)
                  +  1 × match wins
                  +  3 × I(rank <= 4) × I(top-four enabled)
```

Champion and runner-up are mutually exclusive. If enabled, top-four points would be additive, including for a champion or runner-up. The classroom switch is off. Sum contributions from each group's selected teams across all three divisions. Then order groups by **higher total points**, followed by **lower group input ID**. For persisted classroom submissions the input ID is the numeric `external_group_key` (the group slot in the form), falling back to the database group ID if there is no external key. The cohort's count of champions, runners-up, top-four teams, or wins does not break point ties. There are no shared ranks. The first row is overall champion.

| Run 19 group | Men’s contributions | Women’s contributions | Mixed contributions | Total |
|---|---|---|---|---:|
| Alpha Analytics Revised | 943: 10 + 4 = 14, 516: 6 + 2 = 8 | 42: 10 + 4 = 14, 635: 6 + 3 = 9 | 3390: 10 + 3 = 13, 425: 2 | **60** |
| Beta Analytics | 142: 2, 195: 2 | 1178: 2, 329: 1 | 3674: 1, 715: 6 + 3 = 9 | **17** |
| Gamma Analytics | 943: 10 + 4 = 14, 490: 0 | 2509: 0, 329: 1 | 3674: 1, 426: 1 | **17** |

Teams **943**, **329**, and **3674** received identical full credit in both recommending groups. Championship counters, runner-up counters, and match-win counters are useful explanations of the total but do not reorder groups after a tie.

Sources: [scoring each credited group](../../backend/app/tournament_simulation/student_scoring.py), [official rank persistence](../../backend/app/tournament_simulation/persistence.py), [Monte Carlo group ranking](../../backend/app/tournament_simulation/monte_carlo.py), and [group ID mapping](../../backend/app/tournament_simulation/service.py) (`_group_input_id_by_db_id`).

## 8. Reconciliation of official run 19

**A. Why Beta was second and Gamma third.** The two groups each scored **17**. Beta had **0 champions, 1 runner-up and 11 credited wins**. Gamma had **1 champion, 0 runners-up and 7 credited wins**. Their numeric input group IDs were **2** and **3**, with database row IDs **21** and **22** respectively. The official writer sorts by `(-score, group_id)`, so Beta ranked second. Gamma's champion had already contributed 10 points to its total and did not confer an additional tie-break advantage. The result is consistent with the implementation. A course rule that prefers more division champions would require a different published tie-break. The present fallback rewards an arbitrary form slot order when totals tie.

**B. Why 516 finished above 142 in men’s doubles.** Both teams finished **2–2 in matches, 6–6 in games, 0 game differential, and −3 point differential**. Team **195** also finished with two match wins and belonged to the same tie bucket. Its games differential was −2. The three persisted games-won lines form a cycle:

| Persisted match ID | Winner | Opponent | Games won |
|---:|---:|---:|---:|
| 72 | 195 | 142 | 2–1 |
| 74 | 142 | 516 | 2–1 |
| 77 | 516 | 195 | 2–1 |

Each team earned one mini-table win. Team 195 therefore fell behind on game differential. The remaining two still tied, and the code **did not reapply head-to-head** to their smaller subgroup. For seed **5**, the hash for `5:516` begins `4939b6bf`, while `5:142` begins `ad16e642`. The smaller token put **516 second** and **142 third**. Team 142 did beat 516 directly. The outcome follows a one-pass mini-table and seeded fallback, rather than a direct-head-to-head-first rule for the remaining pair. If the intended classroom rule was to reapply head-to-head, this is a methodology mismatch to resolve separately.

Match 74 also illustrates the difference between prediction and outcome. Team 142's base rating was **1,753.5515**, versus **1,831.341** for 516. Its visible win probability was **0.3899** and its contextual Elo probability was **0.4508**, both persisted. The visible closeness was **0.780**. The younger 142 gained **21.5625** rating points from age while 516 lost the same amount. Both got **−25** fatigue, **+22** affinity, and zero region adjustment. Experience added about **8.503** and **8.145** respectively. Team 142 still had the lower effective rating and went on to win the match with its recorded scores **6–11, 11–9, 11–5**.

Database trace: `tournament_group_results`, `tournament_student_groups.external_group_key`, `tournament_submissions`, `tournament_team_results`, `tournament_division_results.summary_payload`, `tournament_official_matches` and `tournament_official_games`, all scoped to event 9 and run 19 where applicable.

## 9. Monte Carlo versus an official realization

A Monte Carlo iteration plays the **entire** tournament for the same saved field and settings. It runs all three divisions, ranks the teams and scores the groups. Across iterations the application counts championship and top-three frequencies, mean finish, team win rate over all played matches, and upset counts relative to visible Elo. It also stores mean group points, mean rank and the full frequency of group ranks. Group championship probability is the rank-1 count divided by iterations. Expected points need not be a possible score on a single day, and the group with the highest mean points need not be the most frequent champion. The official run executes the same underlying match engine once and stores its realized standings, actual group points, matches and game scores.

**Seeds and repeatability.** For iteration index `i` starting at zero, Monte Carlo creates a fresh Python `random.Random(base_seed + i)` and uses the same stream across the scheduled divisions and matches in that iteration. The ranking hash uses the **base seed** throughout, including in later iterations. The official run creates one stream from its run seed and uses that seed for the ranking hash. The service uses 1 as the effective seed for a stored zero or missing seed. With identical data, history, event snapshot, scheduling and implementation, repeating the seed reproduces the draws. Using the same base seed for 500, 1,000 and 10,000 iterations makes the smaller run a prefix of the larger run. This teaches how estimates settle with more samples, but those runs are not independent estimates. Choose a new seed outside those iteration seeds for a clean official classroom demonstration. The persisted event-9 run list contains a 10-iteration run, three 1,000-iteration runs and official run 19. The 500 and 10,000 runs below are proposed demonstration steps, not claimed observations.

| Classroom step | What to compare | Approximate sampling standard error if the title probability is 50% |
|---|---|---:|
| 500 iterations | Record estimated group title chances and mean points. | 2.24 percentage points |
| 1,000 iterations | Compare the size and direction of revisions. Keep the same saved recommendations and base seed for a nested comparison. | 1.58 percentage points |
| 10,000 iterations | Check whether large differences remain and whether close groups are still practically indistinguishable. | 0.50 percentage points |
| One official run with a new seed | Record the realized winner and scores. Explain a plausible upset and the effect of any tie-break. | One complete sporting realization within the model |

The standard errors are the textbook binomial approximation `sqrt(p × (1 − p) / n)`, assuming approximately independent trials. They describe **sampling uncertainty** under the same model. More trials do not fix a regional lookup mismatch, estimate the true size of fatigue, or validate the probability scale against real pickleball. Those are **model uncertainty and specification questions**. A 70% title favorite still loses in roughly 30% of repetitions if the model probability is 70%. A single official result cannot establish whether the forecast was accurate.

Sources: [iteration seeds and aggregates](../../backend/app/tournament_simulation/monte_carlo.py), [official seed and execution](../../backend/app/tournament_simulation/service.py), and [results presentation](../../backend/app/web/routes.py).

## 10. Known limitations and evidence boundaries

| Status | Finding and instructional implication |
|---|---|
| Verified · rating scale | The observed elite tail is intentionally present in generation run 108. Event 9 includes team averages above 4,000 for 42, 635 and 943. These can dominate typical observed averages around 1,500–1,800. Even the maximum ±50 contextual adjustment per side cannot offset a gap in the thousands. Game clamping retains a chance of an upset. These numbers are synthetic ratings alongside other synthetic ratings. |
| Verified · factor semantics | “Hidden bias” refers to contextual adjustment, separate from `initial_skill_seed`. Exact region lookups were ineffective here. Club union logic credited two pairs without a shared club, and cumulative fatigue and recent-pair counters behaved as shown in Section 2. The current tournament never feeds recovery dates or uses the configured 14-day window for its pair workload. Historical and tournament models share formulas but feed them different histories and scheduling contexts. |
| Verified · cutoff change | VAL-02A's comparison of the old December 1 boundary with the completed December snapshot found different observed ratings for approximately **93%** of players and **72 of 150** affected top-25 slot positions. It also identified **421,901 December matches** and approximately **633,173 games** outside the former partnership boundary. These were broader historical population comparisons. They are not the individual pair counts or the effect of the fatigue penalty. FIX-02/03 corrected the rating and match cutoffs, while the activity-window limitation remains. |
| Verified · rankings | Group point ties favor the lower input ID. Division mini-tables are computed once for the full equal-wins bucket. A seeded hash can beat direct results in a residual tie, and an even game configuration has a team-two fallback. Explain these policies before comparing student groups. |
| Verified · precision | The Monte Carlo `_ratio` helper rounds team championship and top-three probabilities, win rates, average finishes and group average ranks to **three decimal places**. Expected group points are also rounded to three decimals. Group title probabilities can be calculated from the stored rank counts. Reported expected match wins are derived from the rounded win rate times the number of opponents. More iterations may improve the underlying estimate without increasing its displayed precision. |
| Not established · model accuracy | This review verified formula execution and reconciled stored results. It did not estimate calibration against real competitions, validate the Elo divisor or contextual coefficients empirically, or establish causal effects. It did not compare alternate rules by rerunning the tournament. |
| Not established · full corpus equality | VAL-03 verified matching historical counts and selected historical record values, including the original observed snapshot and lineage metadata. It did not establish full record-value equality for every historical rating, match, participant or game record. The run-19 verification is confined to its saved inputs, recorded outputs, and deterministic probability checks. |

The [original architecture](NAPA_Monte_Carlo_Tournament_Architecture_v2.md) proposes observable clues to hidden factors, configurable tournament behavior and initially separate country/division contests. Use that document to explain motivation. Use the current code and saved settings for operational claims about today's combined competition.

## 11. Presentation-ready classroom summary

| Slide topic | Suggested visual or numerical example | Discussion question |
|---|---|---|
| What makes a winning pickleball team? | Show two observed player ratings averaged into a team rating, then a stacked bar of age, fatigue, region, affinity and experience adjustments. Split the bars for inputs that vary across the fixture and inputs that are constant or zero. | Would your selection change if the regional lookup worked or fatigue were measured in a true 14-day window? What data would you need? |
| From ratings to probabilities | Plot the unadjusted Elo curve around a 0-point tie and mark +50 and +400. Walk through the illustrative 57.15% to 61.64% adjustment and then one game's random draw. | What does a 61.64% game forecast say about the next game? Would you use the same number for a three-game match? |
| Exploring thousands of possible futures | Show an estimated title probability with sampling ranges at 500, 1,000 and 10,000 iterations. At a 50% benchmark, use the standard errors in Section 9. | When does investing in more runs make sense, and when should the team invest in better model inputs instead? |
| How we crown our champions | Draw three combined division ladders and one consulting-group leaderboard. Show team 943's 14 points flowing to both Alpha and Gamma. Use Beta and Gamma's 17-point tie to reveal the final ranking rule. | Which tie-break would your group defend, and would it change incentives for portfolio selection? |
| Statistical expectations versus sporting reality | Put the Monte Carlo distribution beside one official result. Add the run-19 example where 142 wins directly against 516 yet finishes behind in the full division. | Which outcome would count as evidence of a poor forecasting model, and what would a fair validation sample look like? |

## 12. Technical traceability and reproducibility

| Evidence | Where to inspect |
|---|---|
| Source baseline and design | Checkpoint `3c89d07`. [Original tournament design](NAPA_Monte_Carlo_Tournament_Architecture_v2.md) and [implementation plan](../development/tournament_simulation_implementation_plan.md). |
| Population, observed rating and game history | [`PlayerGenerationConfig`, `initial_skill_seed`, `initial_rating_value`](../../backend/app/generators/players.py), [`RatingUpdateConfig`, `_team_match_summaries`, `_k_factor`](../../backend/app/generators/ratings.py), and [`MatchGenerationConfig` and monthly workloads](../../backend/app/generators/matches.py). Tables include `players`, `player_rating_history`, `player_registrations`, `team_memberships`, `matches`, `match_team_players` and `match_games`. |
| Tournament snapshot and probability | [`source_month_boundary`, `load_validated_tournament_input`](../../backend/app/tournament_simulation/team_loader.py), [`hidden_adjusted_win_probability`](../../backend/app/generators/match_outcome_probabilities.py), [`compute_hidden_team_adjustment_breakdown`](../../backend/app/generators/hidden_performance_bias.py), and [`simulate_match_games`](../../backend/app/generators/games.py). |
| Rankings and reporting | [`summarize_standings`](../../backend/app/tournament_simulation/results_summary.py), [`score_student_groups`](../../backend/app/tournament_simulation/student_scoring.py), [`run_monte_carlo`](../../backend/app/tournament_simulation/monte_carlo.py), [`replace_official_results`](../../backend/app/tournament_simulation/persistence.py), and [official report builder](../../backend/app/web/tournament_results.py). |
| Authoritative database references | Source run **108**, batch **1163**, release **173**. Active `default` config version **109**, row **107**. Event **9**, official run **19**, seed **5**. Compare `config_payload` and both `config_snapshot` values. Inspect `official_score`, `final_rank`, `champion_count`, `runner_up_count`, `match_wins`, `slot_country_code`, the division `summary_payload`, and the persisted match/game winner and score columns. |
