# NAPA Tournament Performance and Scoring Methodology

**EDU-01/02 · Graduate Data Science Strategy and Leadership · Instructor reference for slide preparation**

**December 2026 classroom release.** The accepted application checkpoint is `a16316b45743ed9b904d17a4a43960520fc86e75`. The classroom examples use saved event **9**, tournament date **January 1, 2026**, source generation run **108**, completed source batch **1163**, and student dataset release **173**. Event 9 and SIM-01 runs **20–25** used the saved configuration for active profile `default`, version **109** (database row **107**). Run **19** supplies a pre-methodology comparison on the same fixture.

A published rating summarizes observed history. A model probability describes possible outcomes given the saved inputs. A realized score records what happened in one execution. A sporting rank follows the competition rules applied to those results.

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

The classroom tournament freezes observed ratings and histories at its own snapshot boundary, uses only verified submitted teams, and gives each distinct team in a combined division one match against each opponent. It does not update player ratings, club affiliations, or activity during or after the tournament. Tournament recency uses its own event date and source cutoff. Historical generation keeps its existing batch-relative workload inputs and caller behavior. The student export exposes observable fields such as rating, confidence, geography, demographics, and match history. The player projection explicitly excludes `initial_skill_seed`. Treat the hidden weights in this instructor reference as implementation disclosure. The original design contemplated students inferring contextual effects from observable history.

Sources at the checkpoint: [player generation](../../backend/app/generators/players.py), [historical rating updates](../../backend/app/generators/ratings.py), [monthly matchmaking and workload](../../backend/app/generators/matches.py), [student projection](../../backend/app/exports/student_dataset/projection.py), and [original tournament design](NAPA_Monte_Carlo_Tournament_Architecture_v2.md).

## 2. Tournament snapshot and performance factors

Let **T** be the tournament date and **H** the earlier of T and the first calendar day after the selected source batch month. Eligible ratings and match history come from the selected generation run, with batch sequence at most the selected sequence and record date strictly before H. The classroom cutoff is **January 1, 2026, exclusive**. If T is later than the source cutoff, activity windows still start at T minus the configured days and end before H. A window with no eligible dates contributes zero.

For each validated roster, take the latest eligible observed rating for each player. On the same rating date, the higher rating-history row ID wins. All rating types are eligible, and an older row can supply the rating if the latest month has none. A player without an eligible rating cannot form a valid entry. A team's base rating is the arithmetic mean of its two ratings. Confidence and volatility do not weight this average. The loader reads the historical inputs on the execution snapshot and reuses them for every match and Monte Carlo iteration. Individual fatigue and the other snapshot inputs remain fixed throughout the event.

### Weights, inputs and caps

All adjustments below are in rating points. The keys in this table are relative to `hidden_performance_bias` unless otherwise indicated. The saved classroom snapshot enables the overall adjustment and all five factor switches. A disabled factor contributes zero, and disabling the overall adjustment leaves the observed ratings unadjusted.

| Input or factor | Implemented calculation with saved classroom values |
|---|---|
| Age · `age_advantage` | Use each player's completed years on T and the team mean rounded half-up to two decimals. Multiply opponent mean minus own mean by `points_per_year_gap` (**1.25**). Multiply by `close_match_multiplier` (**1.5**) if visible closeness meets `close_match_competitiveness_threshold` (**0.750**). Clamp to ±`max_rating_points` (**35**). Missing mean age gives zero. |
| Region · `regional_strength` | Map each player's country and home state or province to a configured key. Average the two values, subtract the opponent's average, and clamp to ±`max_rating_points` (**20**). An unmatched subdivision or missing weight gives that player zero. This is independent of roster order. |
| Shared club · `partnership_affinity.same_club_bonus` | **+5 once** if the two players' active club ID sets intersect. Primary and secondary memberships are equivalent. Club membership is evaluated on the source batch month date (**December 1, 2025** here), with `start_date <= date` and `end_date > date` or no end date. One player's membership alone earns zero. |
| Cumulative pair history · `partnership_affinity` | Count **N**, eligible historical matches with the exact unordered pair on the same side, across all source team IDs. The tier is `new_team_penalty` (**−10**) when N = 0, **0** when N is 1–9, `matches_together_bonus_1` (**+8**) when N is 10–24, and `matches_together_bonus_2` (**+12**) when N ≥ 25. The configured thresholds are `matches_together_threshold_1` (**10**) and `matches_together_threshold_2` (**25**). |
| Recent pair history · `partnership_affinity.recent_matches_bonus` | Count **R**, matches meeting the same pair and lineage rules, with dates in `[T − matchmaking.rematch_penalty_window_days, H)`. The saved window is **30 days**, covering **December 2–31, 2025**. Award **+5 once** when R > 0. Opponents never count as partners. Clamp the sum of the cumulative tier, club bonus, and recent bonus to ±`partnership_affinity.max_rating_points` (**25**). |
| Individual workload and recovery · `fatigue` | For each player count **G**, distinct persisted games played with any partner across eligible historical match types in `[T − window_days, H)`. The saved `window_days` is **14**, covering **December 18–31, 2025**. Find the latest eligible match date before H with at least one persisted game, including matches older than the workload window. With G = 0 or at least `recovery_days_threshold` (**3**) calendar days since that match, the penalty is zero. Otherwise use `−min(G × points_per_recent_game, max_rating_penalty)`, with **2** per game and a **25** cap **per player**. Average the two individual penalties for the team adjustment. |
| Experience · `experience` | Apply `log_multiplier` (**2**) × `ln(1 + N)` using cumulative pair history. Multiply by `close_match_multiplier` (**1.25**) if visible closeness meets `close_match_competitiveness_threshold` (**0.750**). Clamp to 0–`max_rating_points` (**15**). Opponent experience does not change this team's absolute adjustment. |
| Combined context · `total_max_rating_points` | Sum age, region, fatigue, affinity and experience after their own caps. Clamp each team's sum to **−50 through +50** and add it to its base rating. Only the resulting rating difference affects Elo. |

| Player home subdivision | Configured regional key | Points |
|---|---|---:|
| US/TX | Texas | +10 |
| US/AZ | Arizona | +8 |
| US/FL | Florida | +15 |
| CA/ON | Ontario | +4 |

The map uses country-qualified subdivision identifiers. Metro labels and substrings do not determine strength. The saved map also contains `Southern California` (**+18**) and `Developing Region` (**−8**). Neither has an approved tournament classification. Missing subdivision data can yield zero regional strength, while missing home geography needed to establish country eligibility remains a validation issue.

The tournament provides its own shared-club flag, regional value, recent-pair count and player-level fatigue adjustment to the shared helpers. The monthly generator retains its original inputs, defaults, batch boundaries and behavior. The configuration weights were preserved across these corrections. [Tournament snapshot loader](../../backend/app/tournament_simulation/team_loader.py), [saved configuration and execution](../../backend/app/tournament_simulation/service.py), [shared contextual factors](../../backend/app/generators/hidden_performance_bias.py).

### Worked snapshot examples from the classroom field

| Concept | Verified example |
|---|---|
| Two-player regional average | Team **635** has one Washington player (0) and one Florida player (+15), for **+7.5** before opponent comparison. Team **42** averages British Columbia (0) and Ontario (+4) for **+2**. |
| Individual workload and recovery | Team **195** player 169066 played **5** games in the window and last played December 30, **2** days before T. The penalty is **−10**. Player 216240 played **4** games and last played December 22, **10** days before T, so the penalty is **0**. The team averages **−5**. Both team **635** players last played December 29, exactly **3** days before T, and both recovered. |
| Genuine shared club | Team **142** has a common active club even though one player also has other clubs. It gets **+5** once. Teams **42** and **715** each had only one club-affiliated roster member at the selected date. Neither gets the bonus. Eligibility fell from **13 of 15** teams to **11 of 15**. |
| Recent versus cumulative history | Team **42** has **74** cumulative pair matches and **7** recent pair matches. It gets **+12** for the cumulative tier and **+5** for recent activity, for **+17** affinity with no club bonus. Its logarithmic experience still uses **74**. All 15 classroom teams had recent matches. In an illustrative case with N = 74 and R = 0, the same tier and experience survive, but the recent bonus is zero. |

## 3. From Elo to game scores and match winners

For ratings A and B, `Elo(A,B) = round₄(1 / (1 + 10^((B − A)/400)))`. Equal ratings give 50%, a 50-point advantage gives 57.15%, and a 400-point advantage gives 90.91%. Adding the same number of points to both teams leaves the probability unchanged. The calculation order is:

1. Compute **visible Elo** from the two base ratings. Compute visible closeness as `round₃(1 − 2 × |p_visible − 0.5|)`. Age and experience use this closeness.
2. Calculate the factors, cap the individual or team amounts where specified, cap the combined adjustment, and add the result to each base rating. Compute **context-adjusted Elo** from these effective ratings. Elo and closeness use half-up rounding.
3. For each game, draw a uniform `u` and add `(u − 0.5) × games_and_scores.upset_probability_boost` to the context-adjusted Elo. The saved boost of **0.15** spans approximately **−0.075 to +0.075**. Clamp to **[0.05, 0.95]**, round half-up to four decimals, and draw a fresh uniform `v`. Team A wins when `v < q_game`. The game bounds apply at this step, after the visible and adjusted Elo calculations.
4. Generate scores from the winning side, the perturbed game probability and additional score draws. Play **all three games** set by `games_and_scores.games_per_match.tournament`. The team with more game wins wins the match.

The saved `games_and_scores.game_target_score` is **11**. For a standard game, game closeness is `C_game = 1 − 2 × |q_game − 0.5|`. The losing score starts at the half-up integer rounding of `1.65 + (9 − 1.65) × C_game²`, receives a uniform integer offset from **−2 to +2**, and is clamped to **0–9**. The `games_and_scores.score_noise_std_dev` value of **1.5** rounds half-up to the integer spread. The winner scores 11. The saved `win_by_two_rule_enabled` flag is true and `win_by_two_extension_rate` is **0.10**, both under `games_and_scores`. This branch starts at **12–10**. Up to four extra tied-score pairs can increase both scores, with initial continuation probability `0.15 + 0.35 × C_game` multiplied by **0.55** after each added pair. All recorded games feed division game and point differentials. An even tournament game-count configuration would select team two when game wins tie. That fallback cannot occur with the accepted three-game format. [Elo implementation](../../backend/app/generators/match_outcome_probabilities.py), [game engine](../../backend/app/generators/games.py), [tournament match wrapper](../../backend/app/tournament_simulation/match_simulator.py).

### Worked matchup and combined cap · team 329 versus team 1178

The saved run 19 matchup (match **97**) provides the pre-methodology inputs and adjusted Elo. SIM-01 recomputed its deterministic probabilities under the accepted factors, holding the roster, lineage and base inputs fixed. Team 329's visible Elo remained **53.94%**, with closeness **0.921**. Both 329 players map to Florida and both 1178 players are in Nova Scotia, so their relative region adjustments are **+15** and **−15**. Both teams recovered. This replaced a **−25** fatigue adjustment for each side under the old input, while their affinity and logarithmic experience stayed the same.

| Rating points | Team 329 | Team 1178 |
|---|---:|---:|
| Base rating | 1739.0640 | 1711.5995 |
| Age | −35 | +35 |
| Region | +15 | −15 |
| Fatigue | 0 | 0 |
| Affinity | +22 | +22 |
| Experience | +8.7413 | +8.9588 |
| Total before combined cap | +10.7413 | +50.9588 |
| Total after combined cap | +10.7413 | +50.0000 |
| Effective rating | 1749.8053 | 1761.5995 |

The rounded context-adjusted Elo for 329 rose from **43.88% to 48.30%**, the largest change among the 30 classroom matchups (**+4.42 percentage points**). Across the fixture all 30 observed player ratings, 15 base team ratings and 30 visible probabilities matched the comparison baseline. Adjusted probabilities changed in **17 of 30** matchups, and the combined cap bound on **11 of 60** team-sides.

**Game odds and match odds.** The **48.30%** is the Elo input to each game draw. As a teaching simplification, three independent games with fixed `q = 0.4830` give a majority-win probability of `3q²(1 − q) + q³ ≈ 47.45%`. The actual engine uses the per-game perturbation, bounds and rounding above. In official run **25**, match **127**, team 329 won **2–1** with scores **6–11, 12–10 and 11–6**. One realization can go either way without invalidating the forecast.

## 4. Standings, scoring and championship probabilities

### Division standings · FIX-11

Each group recommends one Canadian and one US team per division. Teams in each division form a single combined Canada–USA round robin. A repeated recommendation shares one competing team and one set of match results across the relevant groups. Event 9 has **3 groups, 18 recommendations, 15 distinct teams and 5 teams per division**. Each team plays four opponents. A complete realization has **10 matches per division, 30 matches and 90 games**.

Rank each division by the following sporting criteria, highest first:

1. Overall match wins.
2. Head-to-head match wins within the current tied group.
3. Overall game differential, games won minus games lost.
4. Overall point differential, points scored minus points conceded.

Whenever head-to-head, game differential or point differential splits a tied group, preserve the order of the separated buckets and **restart at head-to-head within each strictly smaller unresolved bucket**. If a criterion does not split a group, move to the next one. Smaller recursive groups and forward progression through unsplitting criteria guarantee termination. A fully unresolved group shares its sporting rank. Team ID only orders the display within that rank.

The rules use **standard competition ranking**. For example, `1, 2, 2, 4, 5` gives two runners-up, `1, 1, 3, 4, 5` gives joint champions with no runner-up, and `1, 2, 2, 2, 5` gives three runners-up. Both execution modes use these ranks. Official results report every champion and runner-up using the recorded standings, and older saved results retain their original ranks. [Division ranking](../../backend/app/tournament_simulation/results_summary.py), [official results presentation](../../backend/app/web/tournament_results.py).

### Consulting group scoring and ranking · FIX-10

Under saved `tournament_scoring`, every rank-one team earns **10** championship points and every rank-two team earns **6** runner-up points. Each match win earns **1** point. The optional **+3** top-four award applies to each actual sporting rank at most four when `top_four_points_enabled` is true. It is **off** for the classroom fixture. A skipped rank two earns no runner-up points. For example, in an illustrative **1, 1, 3, 4, 5** finish, each joint champion earns a full 10 plus its own match-win points. Every recommending group receives the **full** points and counters for each of its teams, including teams shared with other groups.

The same pure group ranking function breaks ties in both modes, in this order:

1. Highest total points.
2. Most division champions credited.
3. Most division runners-up credited.
4. Most credited match wins.
5. Seeded pseudo-random order based on the stable persisted group identity. Sort ascending by the bytes of SHA-256 of ASCII `consulting-group:<seed>:<stable_group_id>`. The stable ID resolves a digest collision.

The fallback uses the official run seed or that Monte Carlo iteration's effective seed. It is independent of submission form order and consumes no game RNG draws. Unlike the division standings, consulting groups always receive unique ranks. [Scoring and ranking](../../backend/app/tournament_simulation/student_scoring.py), [official persistence](../../backend/app/tournament_simulation/persistence.py).

### Worked tie-breaks · read-only run 19 comparison

The recorded outcomes and old standings initially gave Alpha **60**, Beta **17** and Gamma **17**, in that order. If only FIX-10 is applied while keeping the original division ranks, Gamma takes second. It has **1 champion** to Beta's **0**, even though Beta has **1 runner-up and 11 wins** to Gamma's **0 and 7**.

In men's doubles, three teams tied on two match wins. The mini-table was circular. Team **195** beat **142**, **142** beat **516**, and **516** beat **195**, each 2–1. All had one mini-table win. Overall game differential placed **195** below **142** and **516**. Restarting head-to-head for the two remaining teams puts **142 second** and **516 third** on their direct result. Applying both fixes with match outcomes fixed gives **Alpha 54, Beta 23, Gamma 17**. Six runner-up points move from Alpha's recommendation of 516 to Beta's recommendation of 142. Run 19's persisted ranks and points remain as recorded.

### Why title probabilities have different totals

A division title estimate is the fraction of iterations in which the team finished first, outright or jointly. Each joint champion counts once. The sum across teams equals the average number of champions per iteration before rounding, so it can exceed 100%. For example, if 90 of 100 iterations have one champion and 10 have two, the division sum is **110%**. Shared ranks also feed average finish and the rank-at-most-three statistic directly. Group title estimates use the frequency of each unique overall rank-one group, so their underlying probabilities sum to **100%**. [Monte Carlo accumulation](../../backend/app/tournament_simulation/monte_carlo.py).

## 5. SIM-01 acceptance results

The runs below used the same saved field and configuration. Monte Carlo iteration `i`, starting at zero, uses `base_seed + i` for its fresh game RNG and any group-ranking fallback. The official run uses its own seed. The 500-, 1,000- and 10,000-iteration runs therefore use nested samples. The smaller runs are prefixes of the larger ones. Timing is persisted enqueue-to-completion wall time in the isolated acceptance environment, including job overhead. These are single measurements, so the 10-iteration timing does not establish a slower simulation rate.

### Monte Carlo · group title estimates and expected points

| SIM-01 run | Run / job | Iterations | Seed | Wall time | Title estimates Alpha / Beta / Gamma | Expected points Alpha / Beta / Gamma |
|---|---|---:|---:|---:|---|---|
| A | 20 / 267 | 10 | 12345 | 2.952 s | 100% / 0% / 0% | 63.500 / 13.300 / 19.600 |
| B | 21 / 268 | 500 | 12345 | 2.095 s | 100% / 0% / 0% | 59.806 / 17.364 / 21.178 |
| C | 22 / 269 | 1,000 | 12345 | 3.397 s | 100% / 0% / 0% | 59.772 / 17.343 / 21.024 |
| D | 23 / 270 | 10,000 | 12345 | 28.520 s | 99.98% / 0.02% / 0% | 59.810 / 17.333 / 20.994 |
| E | 24 / 271 | 500 | 12345 | 2.036 s | 100% / 0% / 0% | 59.806 / 17.364 / 21.178 |
| F · official | 25 / 272 | 1 | 98765 | 0.193 s | Realized standings below | Realized points below |

The repeated 500-iteration run matched the original **exactly** across **15 team, 3 division and 3 group result records**, including the group rank distributions, after excluding execution metadata and IDs. In run 23, **Alpha won 9,998** of the 10,000 tournaments, **Beta won two**, and **Gamma won zero**. Beta's two wins occurred after the first 1,000 iterations. The saved Monte Carlo aggregates establish the two first-place finishes. They do not retain the individual match paths or exact iteration seeds for those finishes.

### Monte Carlo · estimated division title chances

| Division | Team | Run 21 · 500 | Run 22 · 1,000 | Run 23 · 10,000 | Run 23 mean match wins¹ |
|---|---:|---:|---:|---:|---:|
| Men | 943 | 99.4% | 99.4% | 99.0% | 3.968 |
| Men | 142 | 0.0% | 0.2% | 0.4% | 1.928 |
| Men | 195 | 0.4% | 0.3% | 0.3% | 1.684 |
| Men | 516 | 0.2% | 0.1% | 0.3% | 2.208 |
| Men | 490 | 0.0% | 0.0% | 0.0% | 0.208 |
| Women | 42 | 86.0% | 84.8% | 84.3% | 3.820 |
| Women | 635 | 14.0% | 15.2% | 15.7% | 3.132 |
| Women | 329 | 0.0% | 0.0% | 0.0% | 1.408 |
| Women | 1178 | 0.0% | 0.0% | 0.0% | 1.456 |
| Women | 2509 | 0.0% | 0.0% | 0.0% | 0.180 |
| Mixed | **3390** | **44.8%** | **47.1%** | **48.0%** | 3.036 |
| Mixed | 425 | 35.4% | 33.5% | 33.0% | 2.768 |
| Mixed | 3674 | 13.8% | 12.8% | 12.8% | 2.160 |
| Mixed | 715 | 5.8% | 6.5% | 6.0% | 1.644 |
| Mixed | 426 | 0.2% | 0.1% | 0.2% | 0.396 |

¹ Four matches per team multiplied by stored, rounded win rate. The team title probability is stored to three decimals as a fraction, so a displayed 0.0% alone cannot establish zero underlying wins. The stored division sums are 100% in these runs. That observation does not change the shared-title aggregation rule.

### Official run 25 · realized standings

SIM-01 reconciled all **30 matches and 90 game scores** with the saved official records, including match winners, game and point totals, and scoring. Each division had distinct match-win totals, so no tie-break or shared sporting rank was needed. The seed was **98765**, outside the Monte Carlo seed range used here.

| Rank | Men · team (wins, game diff., point diff.) | Women · team (wins, game diff., point diff.) | Mixed · team (wins, game diff., point diff.) |
|---:|---|---|---|
| 1 | 943 (4, +10, +82) | 42 (4, +10, +84) | 3390 (4, +8, +51) |
| 2 | 142 (3, +2, −8) | 635 (3, +6, +61) | 425 (3, +2, +25) |
| 3 | 516 (2, 0, +10) | 329 (2, 0, −11) | 3674 (2, 0, +11) |
| 4 | 195 (1, −2, −14) | 1178 (1, −4, −36) | 715 (1, −2, −18) |
| 5 | 490 (0, −10, −70) | 2509 (0, −12, −98) | 426 (0, −8, −69) |

Alpha is saved as **Alpha Analytics Revised**. Team contribution pairs below are **Canada + US** for each division, in portfolio order. Points in each pair include the placement and match-win awards.

| Overall rank | Consulting group | Men's points | Women's points | Mixed points | Champion points | Runner-up points | Win points | Total |
|---:|---|---|---|---|---|---|---:|---:|
| 1 | Alpha Analytics Revised | 943 **14** + 516 **2** | 42 **14** + 635 **9** | 3390 **14** + 425 **9** | 3 × 10 | 2 × 6 | 20 | **62** |
| 2 | Gamma Analytics | 943 **14** + 490 **0** | 2509 **0** + 329 **2** | 3674 **2** + 426 **0** | 1 × 10 | 0 × 6 | 8 | **18** |
| 3 | Beta Analytics | 142 **9** + 195 **1** | 1178 **1** + 329 **2** | 3674 **2** + 715 **1** | 0 × 10 | 1 × 6 | 10 | **16** |

The unique teams earned **78** points altogether, from 30 champion points, 18 runner-up points, and 30 match-win points. Shared recommendations added **18** group credits, with **14** for 943 and **2 each** for 329 and 3674. Thus **62 + 18 + 16 = 96** group points. The same totals reconcile as **40** credited championship points, **18** runner-up points and **38** credited match wins. No top-four points were awarded.

## 6. Statistical expectations and sporting reality

- **What the estimate means.** A 48.0% mixed title estimate for 3390 describes the share of model realizations with that team first, including joint first. Expected points average the possible results. Alpha's 59.810 expected points in run 23 and 62 actual points in run 25 answer different questions.
- **Sampling uncertainty.** With approximately independent iterations, a proportion has standard error `sqrt(p × (1 − p) / n)`. At a 50% benchmark it is about **2.24, 1.58 and 0.50 percentage points** for 500, 1,000 and 10,000 iterations. Increasing the sample reduces typical sampling error at a rate of about `1/sqrt(n)`. Estimates can move in either direction. The 3390 series is one nested example, with diminishing sampling error rather than a required pattern of numerical change.
- **Rare outcomes and apparent certainty.** Alpha's 500-for-500 result means no loss was observed in that sample. The 10,000-run sample included two Beta championships. If a rare outcome has probability 0.02%, the illustrative probability of observing none in 500 independent trials is `(1 − 0.0002)^500 ≈ 90.5%`. The 0.02% here illustrates the scale using Beta's estimate. An estimate of 100% or 0% does not establish certainty or impossibility. Plugging either endpoint into the standard-error formula cannot measure the uncertainty at that boundary.
- **Model uncertainty.** More iterations reduce sampling noise under the saved model. They cannot establish that the Elo scale, fatigue, ages, geographies or synthetic rating tail accurately represent real competitions. Calibration asks whether outcomes assigned similar probabilities actually occur at those rates in appropriate validation data.
- **Decision quality and realized outcomes.** A sound recommendation can have strong expected points or win probability and still lose a close match or a whole event. An official execution plays one complete round robin and awards points under the published rules. Its scorecards determine the classroom result, while repeated realizations support a statistical forecast. To assess a recommendation, consider the information and decision criterion available when it was made.

## 7. Remaining limitations and integrity scope

| Status | Finding and teaching implication |
|---|---|
| Corrected for tournament execution | Genuine shared-club intersection, two-player regional strength, a separately windowed recent-pair bonus, player-level fatigue and recovery, the group ranking hierarchy, and recursive division ties with shared ranks are implemented. The accepted changes preserve the historical generator's behavior and earlier recorded results. |
| Deferred geography | Southern California and Developing Region have configured values without approved tournament geographic classifications. Unmapped subdivisions or missing weights contribute zero. Region is a contextual adjustment, with no causal interpretation established. |
| Hidden and observed ratings | The stored initial hidden skill seed is synthetic generation metadata. Tournament strength starts from observable rating history and adds contextual adjustments. There is no separately tracked latent player trajectory in the outcome path. |
| Extreme synthetic ratings | Observed ratings above 4,000 are present, including the base averages for teams 42, 635 and 943. A per-side contextual cap of 50 points has limited effect on gaps in the thousands. The per-game clamp still leaves room for upsets. |
| Calibration and model consistency | The evidence verifies formula execution on the saved synthetic fixture. It does not establish real-world calibration, causal effects, or that historical and tournament outcomes represent the same statistical process. They share Elo and game helpers, but use different snapshots, workload inputs and competition rules. |
| Frozen workload | Fatigue is fixed at the execution snapshot. Game order, rest between tournament matches and accumulated tournament games do not change it. |
| Result granularity | Monte Carlo team probabilities, win rates, average finishes and group mean points/ranks are rounded to three decimal places in storage. Group rank counts retain exact frequencies. SIM-01's repeatability check concerns stored aggregates for the accepted fixture. It does not reconstruct rare-iteration game histories. No sporting ranks were shared in the official run 25 standings. |
| VAL-04 · isolated database integrity passed | VAL-04 compared all **54** tables against CHK-01 at the pre-methodology checkpoint `c7a3b03ffd1e3f2c90bf697993a0c8eb6b87a305` (tag `napa-2026-pre-methodology-corrections`) using matching content serialization and order-independent SHA-256 fingerprints. **47** tables matched in full and the other **7** matched for every pre-existing row after excluding SIM-01's authorized lineage. Total rows changed from **151,490,194** to **151,490,452**, exactly **258** authorized new rows. Schema, ownership, access control, roles and configuration matched, with seven existing sequences advancing by the authorized counts. |
| Certification scope | The content certification compares the isolated `pickleball_test` database, cluster `7715538344500641830`, with its CHK-01 baseline. VAL-03's original-production comparison verified historical counts and selected record values. Full original-production record-value equality is outside that evidence. This document reuses the accepted SIM-01 and VAL-04 results. |

The 258 additions were **6 runs** (20–25), **6 jobs** (267–272), **18 division results**, **18 group results**, **90 team results**, and run 25's **30 official matches** and **90 official games**.

## 8. Slide-ready teaching sequence

| Topic | Takeaway | Suggested visual | Classroom discussion |
|---|---|---|---|
| 1. Synthetic data generation | Seeded generation creates people, clubs, teams and dated observations used by the student dataset. | Timeline from population draws to monthly matches, game scores and rating history. Mark the January 1 cutoff. | Which features would you test for representativeness before advising a team? |
| 2. Hidden versus observed player ratings | A synthetic initialization seed and an observable history-derived rating are different fields. The tournament takes the latest qualifying observed ratings. | Parallel tracks for the initial skill seed and the observed rating series. Highlight the two observed values entering a team's mean. | How might sparse histories or capped ratings affect the reliability of a team recommendation? |
| 3. Team performance factors and weighting | Five contextual factors adjust a team's observed strength, with physical and historical inputs frozen at the snapshot. | Waterfall for 1178 versus 329, highlighting the +50 cap. Add the two-player workload example for team 195. | Which adjustment requires the strongest evidence before transferring the model to a different population? |
| 4. Elo probability methodology | Point differences map nonlinearly to game odds. The visible and contextual odds answer different conditional questions. | Elo curve with 0, +50 and +400 rating anchors. Mark 329's 43.88% → 48.30% change and unchanged 53.94% visible value. | Why can a team with the higher visible rating have a below-50% adjusted game probability? |
| 5. Game and match simulation | The engine draws winners and scores for all three games. A majority determines the match winner and every point can affect a division tie-break. | Three game cards for official match 127 alongside the fixed-game-probability majority formula. | How does playing the third game after two wins affect the standings? |
| 6. Monte Carlo convergence | More trials narrow typical sampling variation and improve the chance of seeing rare finishes. | Three nested sample markers for 3390 at 44.8%, 47.1%, 48.0%. Annotate Beta's two titles and the exact 500-run repeat. | What would make another 10,000 iterations valuable, and what questions would still require better data? |
| 7. Championship scoring and ranking | Sporting ties may create multiple division winners. Shared recommendations receive full credit, and the group hierarchy still yields one winner. | Draw the run 19 three-team mini-table, then the smaller head-to-head. Show 943's 14 points credited to both Alpha and Gamma in run 25. | What strategic incentives follow from awarding full points to joint champions and to multiple groups recommending the same team? |
| 8. Statistical expectations versus sporting reality | A strong analytical recommendation can lose on the day. Official points come from one complete realization. | Place the Monte Carlo mean points and title frequencies next to actual run 25 points and ranks. | How would you evaluate decision quality separately from who won this tournament? |

## 9. Evidence and implementation references

| Scope | Reference |
|---|---|
| Accepted corrections | Shared club `d088dcb`, region `6188d38`, recent pair activity `6d78bbb`, fatigue `e3747df`, consulting group ranking `1c6ca70`, and division sporting ranks `37d1458`. |
| Accepted SIM-01 records | Event **9**, runs **20–25**, jobs **267–272**. The saved configuration is in event and run `config_snapshot` payloads. Results are in `tournament_team_results`, `tournament_division_results`, `tournament_group_results`, `tournament_official_matches` and `tournament_official_games`. The rank distribution supplies exact group title counts. |
| Baseline comparison | Run **19** for pre-methodology deterministic probabilities and recorded outcomes. CHK-01 for frozen isolated content and configuration fingerprints. VAL-04 for post-SIM-01 integrity. |
| Operational model and original design | [Snapshot loader](../../backend/app/tournament_simulation/team_loader.py), [execution service](../../backend/app/tournament_simulation/service.py), [Monte Carlo aggregates](../../backend/app/tournament_simulation/monte_carlo.py), [original tournament architecture](NAPA_Monte_Carlo_Tournament_Architecture_v2.md). The original architecture records the design intent. The frozen code and saved settings define the accepted release behavior. |
