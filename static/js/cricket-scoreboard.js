(() => {
    const board = document.getElementById("public-cricket-scoreboard");
    if (!board) {
        return;
    }

    const homeTeamId = board.dataset.homeTeamId;
    const awayTeamId = board.dataset.awayTeamId;
    const homeTeamName = board.dataset.homeTeamName;
    const awayTeamName = board.dataset.awayTeamName;
    const deliveryTrack = document.getElementById("public-over-balls");
    let renderedDeliverySignature = "";

    function ordinal(value) {
        const remainder = value % 100;
        const suffix = remainder >= 11 && remainder <= 13
            ? "th"
            : value % 10 === 1
                ? "st"
                : value % 10 === 2
                    ? "nd"
                    : value % 10 === 3 ? "rd" : "th";
        return `${value}${suffix}`;
    }

    function deliveryClass(marker) {
        if (marker === "W") {
            return "is-wicket";
        }
        if (/^Nb/i.test(marker)) {
            return "is-no-ball";
        }
        if (marker === "4") {
            return "is-four";
        }
        if (marker === "6") {
            return "is-six";
        }
        if (/^Wd/i.test(marker)) {
            return "is-wide";
        }
        if (/^(B|Lb)/i.test(marker)) {
            return "is-bye";
        }
        return "is-complete";
    }

    function renderRecentDeliveries(deliveries) {
        if (!deliveryTrack) {
            return;
        }
        const recentDeliveries = deliveries.slice(-100).map(delivery => {
            if (typeof delivery === "string") {
                return { marker: delivery, over: null };
            }
            return {
                marker: String(delivery.marker || ""),
                over: Number(delivery.over) || null,
                innings: Number(delivery.innings) || null
            };
        }).filter(delivery => delivery.marker);
        const signature = JSON.stringify(recentDeliveries);
        if (signature === renderedDeliverySignature) {
            return;
        }
        renderedDeliverySignature = signature;

        const fragment = document.createDocumentFragment();
        const newestFirst = recentDeliveries.slice().reverse();
        newestFirst.forEach((delivery, index) => {
            const circle = document.createElement("span");
            circle.className = `cricket-over-ball ${deliveryClass(delivery.marker)}`;
            circle.textContent = delivery.marker;
            circle.setAttribute(
                "aria-label",
                `Recent delivery ${index + 1}: ${delivery.marker}`
            );
            fragment.appendChild(circle);
            const olderDelivery = newestFirst[index + 1];
            if (
                olderDelivery &&
                delivery.over &&
                olderDelivery.over &&
                (
                    delivery.over !== olderDelivery.over ||
                    delivery.innings !== olderDelivery.innings
                )
            ) {
                const separator = document.createElement("span");
                separator.className = "cricket-over-separator";
                separator.textContent = `${ordinal(olderDelivery.over)} |`;
                separator.setAttribute(
                    "aria-label",
                    `End of ${ordinal(olderDelivery.over)} over`
                );
                fragment.appendChild(separator);
            }
        });
        deliveryTrack.replaceChildren(fragment);
        deliveryTrack.scrollLeft = 0;
    }

    function setText(id, value) {
        const element = document.getElementById(id);
        if (!element) {
            return;
        }
        const nextValue = String(value);
        if (element.textContent !== nextValue &&
            (id === "public-home-score" || id === "public-away-score")) {
            element.classList.remove("score-updated");
            void element.offsetWidth;
            element.classList.add("score-updated");
        }
        element.textContent = nextValue;
    }

    function setTeamRole(id, teamId, battingTeamId, bowlingTeamId) {
        const element = document.getElementById(id);
        if (!element) {
            return;
        }
        const role = teamId === battingTeamId
            ? "Batting team"
            : teamId === bowlingTeamId ? "Bowling team" : "";
        element.textContent = role;
        element.hidden = !role;
        element.classList.toggle("is-batting", role === "Batting team");
        element.classList.toggle("is-bowling", role === "Bowling team");
    }

    function formatTeamScore(score, stats) {
        return stats && ("balls" in stats || "wickets" in stats)
            ? `${score}/${stats.wickets || 0}`
            : String(score);
    }

    function formatOvers(stats) {
        return stats && stats.overs !== undefined ? `${stats.overs} overs` : "Overs —";
    }

    function updateInningsScoreboards(data, state, homeStats, awayStats) {
        const teamsByInnings = data.batting_team_by_innings ||
            state.batting_team_by_innings || {};
        const currentInnings = Number(state.innings_number || 1);
        const teamNames = {
            [homeTeamId]: homeTeamName,
            [awayTeamId]: awayTeamName
        };
        const teamCards = {
            [homeTeamId]: document.getElementById("public-home-team-card"),
            [awayTeamId]: document.getElementById("public-away-team-card")
        };
        const scoreboardTeams = document.getElementById("public-scoreboard-teams");
        const scoreboardCenter = document.getElementById("public-scoreboard-center");

        [1, 2].forEach(innings => {
            const teamId = String(teamsByInnings[String(innings)] || "");
            const stats = teamId === homeTeamId
                ? homeStats
                : teamId === awayTeamId ? awayStats : {};
            const score = teamId === homeTeamId
                ? data.home_score
                : teamId === awayTeamId ? data.away_score : "—";
            const wickets = teamId
                ? stats.wickets === undefined ? 0 : stats.wickets
                : "—";
            const teamName = teamNames[teamId] || "Batting team not selected";
            const inningsState = !teamId
                ? "Not started"
                : currentInnings > innings || (currentInnings === innings && state.innings_complete)
                    ? "Completed"
                    : currentInnings === innings ? "In progress" : "Not started";
            const inningsLabel = innings === 1 ? "1st Innings" : "2nd Innings";
            const scoreDisplay = teamId
                ? formatTeamScore(score, stats)
                : "—";

            setText(`public-innings-${innings}-team`, teamName);
            setText(`public-innings-${innings}-state`, inningsState);
            setText(`public-innings-${innings}-total`, scoreDisplay);
            setText(`public-innings-${innings}-overs`, teamId ? stats.overs || "0.0" : "—");
            setText(`public-innings-${innings}-wickets`, wickets);
            setText(`public-innings-${innings}-extras`, teamId ? stats.extras || 0 : "—");
            setText(`public-innings-${innings}-run-rate`, teamId ? stats.run_rate || "0.00" : "—");

            const teamCard = teamCards[teamId];
            const inningsBadge = teamCard && teamCard.querySelector(".cricket-team-innings");
            if (inningsBadge) {
                inningsBadge.textContent = inningsLabel;
                inningsBadge.hidden = !teamId;
            }
        });

        const firstBattingTeamId = String(teamsByInnings["1"] || "");
        if (scoreboardTeams && scoreboardCenter && firstBattingTeamId === awayTeamId) {
            scoreboardTeams.insertBefore(teamCards[awayTeamId], scoreboardCenter);
            scoreboardTeams.appendChild(teamCards[homeTeamId]);
        } else if (scoreboardTeams && scoreboardCenter && firstBattingTeamId === homeTeamId) {
            scoreboardTeams.insertBefore(teamCards[homeTeamId], scoreboardCenter);
            scoreboardTeams.appendChild(teamCards[awayTeamId]);
        }
    }

    function formatBatter(playerId, names, scores, nameElement, figuresElement) {
        const name = names[String(playerId)] || "";
        const figures = scores[String(playerId)] || {};
        setText(nameElement, name || "—");
        setText(
            figuresElement,
            name
                ? `${figures.runs || 0} (${figures.balls || 0}) · 4s ${figures.fours || 0} · 6s ${figures.sixes || 0}${figures.out ? " · out" : ""}`
                : ""
        );
    }

    function appendScorecardCell(row, value, className) {
        const cell = document.createElement("td");
        cell.textContent = String(value);
        if (className) {
            cell.className = className;
        }
        row.appendChild(cell);
    }

    function renderScorecard(state, names) {
        const batterScores = state.batter_scores || {};
        const battingOrders = state.batting_order_by_innings || {};
        [1, 2].forEach(innings => {
            const battingBody = document.getElementById(`public-batting-scorecard-${innings}`);
            const bowlingBody = document.getElementById(`public-bowling-scorecard-${innings}`);
            if (!battingBody || !bowlingBody) {
                return;
            }

            const battingRows = document.createDocumentFragment();
            const orderedIds = (battingOrders[String(innings)] || []).map(String);
            Object.keys(batterScores).forEach(playerId => {
                if (
                    Number((batterScores[playerId] || {}).innings || 1) === innings &&
                    !orderedIds.includes(playerId)
                ) {
                    orderedIds.push(playerId);
                }
            });
            orderedIds.forEach(playerId => {
                const figures = batterScores[playerId] || {};
                const runs = Number(figures.runs || 0);
                const balls = Number(figures.balls || 0);
                const row = document.createElement("tr");
                appendScorecardCell(row, names[playerId] || `Player ${playerId}`);
                appendScorecardCell(row, runs, "numeric");
                appendScorecardCell(row, balls, "numeric");
                appendScorecardCell(row, Number(figures.fours || 0), "numeric");
                appendScorecardCell(row, Number(figures.sixes || 0), "numeric");
                appendScorecardCell(
                    row,
                    balls ? (runs * 100 / balls).toFixed(2) : "—",
                    "numeric"
                );
                appendScorecardCell(row, figures.out ? "Out" : "Not out");
                battingRows.appendChild(row);
            });

            const bowlingStats = state.bowler_stats || {};
            const bowlingRows = document.createDocumentFragment();
            Object.keys(bowlingStats).forEach(playerId => {
                const figures = bowlingStats[playerId] || {};
                if (Number(figures.innings || 1) !== innings) {
                    return;
                }
                const balls = Number(figures.balls || 0);
                const conceded = Number(figures.runs_conceded || 0);
                const row = document.createElement("tr");
                appendScorecardCell(row, names[playerId] || `Player ${playerId}`);
                appendScorecardCell(row, `${Math.floor(balls / 6)}.${balls % 6}`, "numeric");
                appendScorecardCell(row, conceded, "numeric");
                appendScorecardCell(row, Number(figures.wickets || 0), "numeric");
                appendScorecardCell(
                    row,
                    balls ? (conceded * 6 / balls).toFixed(2) : "0.00",
                    "numeric"
                );
                bowlingRows.appendChild(row);
            });
            battingBody.replaceChildren(battingRows);
            bowlingBody.replaceChildren(bowlingRows);
        });
    }

    async function refreshPublicScore(data) {
        if (!data) {
            const response = await fetch(board.dataset.scoreUrl, {
                headers: { "Accept": "application/json" }
            });
            if (!response.ok) {
                throw new Error(`Score refresh failed with status ${response.status}`);
            }
            data = await response.json();
        }
        const state = data.sport_state && data.sport_state.cricket
            ? data.sport_state.cricket
            : {};
        const names = data.cricket_players || {};
        const homeStats = data.home_statistics || {};
        const awayStats = data.away_statistics || {};
        const batterScores = state.batter_scores || {};
        const bowlerStats = (state.bowler_stats || {})[String(state.bowler_id)] || {};
        const battingTeamId = String(state.batting_team_id || "");
        const bowlingTeamId = String(state.bowling_team_id || "");
        setTeamRole("public-home-team-role", homeTeamId, battingTeamId, bowlingTeamId);
        setTeamRole("public-away-team-role", awayTeamId, battingTeamId, bowlingTeamId);
        updateInningsScoreboards(data, state, homeStats, awayStats);
        const battingStats = battingTeamId === homeTeamId
            ? homeStats
            : battingTeamId === awayTeamId ? awayStats : {};
        const overBalls = (data.current_over_balls || []).slice(0, 6);
        renderRecentDeliveries(
            data.recent_deliveries || state.recent_deliveries || []
        );
        const totalBalls = Number(battingStats.balls || 0);
        const overNumber = overBalls.length === 6
            ? Math.max(1, Math.ceil(totalBalls / 6))
            : Math.floor(totalBalls / 6) + 1;

        setText("public-home-score", formatTeamScore(data.home_score, homeStats));
        setText("public-away-score", formatTeamScore(data.away_score, awayStats));
        setText("public-home-overs", formatOvers(homeStats));
        setText("public-away-overs", formatOvers(awayStats));
        setText("public-home-run-rate", homeStats.run_rate === undefined ? "—" : homeStats.run_rate);
        setText("public-away-run-rate", awayStats.run_rate === undefined ? "—" : awayStats.run_rate);
        const homeRequiredRate = document.getElementById("public-home-required-run-rate");
        const awayRequiredRate = document.getElementById("public-away-required-run-rate");
        const requiredRate = data.required_run_rate;
        if (homeRequiredRate && awayRequiredRate) {
            homeRequiredRate.hidden = battingTeamId !== homeTeamId || requiredRate === null || requiredRate === undefined;
            awayRequiredRate.hidden = battingTeamId !== awayTeamId || requiredRate === null || requiredRate === undefined;
            if (requiredRate !== null && requiredRate !== undefined) {
                const rateText = Number(requiredRate).toFixed(2);
                setText("public-home-required-run-rate-value", rateText);
                setText("public-away-required-run-rate-value", rateText);
            }
        }
        setText("public-home-extras", homeStats.extras || 0);
        setText("public-away-extras", awayStats.extras || 0);
        setText("public-match-status", data.status_display);
        const statusElement = document.getElementById("public-match-status");
        const liveIndicator = document.getElementById("public-match-live-indicator");
        const hasWinner = data.status === "completed" && Boolean(data.winner);
        if (statusElement && data.status) {
            ["scheduled", "live", "completed", "postponed", "cancelled"].forEach(status => {
                statusElement.classList.remove(`status-${status}`);
            });
            statusElement.classList.add(`status-${data.status}`);
        }
        if (liveIndicator) {
            liveIndicator.hidden = data.status !== "live" && !hasWinner;
            liveIndicator.textContent = data.status === "live"
                ? "LIVE"
                : hasWinner ? `Winner: ${data.winner}` : "";
            liveIndicator.classList.toggle("status-live", data.status === "live");
            liveIndicator.classList.toggle("status-winner", hasWinner);
            liveIndicator.dataset.matchWinner = String(hasWinner);
        }
        if (hasWinner && window.celebrateMatchWinner) {
            window.celebrateMatchWinner();
        }
        const isCompleted = data.status === "completed";
        const overTracker = document.getElementById("public-over-tracker");
        const scoreboardPlayers = document.getElementById("public-scoreboard-players");
        const inningsSummary = document.getElementById("public-innings-summary");
        const fullScorecard = document.getElementById("public-full-scorecard");
        const supportingContent = document.getElementById("public-match-supporting-content");
        if (overTracker) {
            overTracker.hidden = isCompleted;
        }
        if (scoreboardPlayers) {
            scoreboardPlayers.hidden = isCompleted;
        }
        if (inningsSummary) {
            inningsSummary.hidden = isCompleted;
        }
        if (fullScorecard) {
            fullScorecard.open = isCompleted;
        }
        if (supportingContent && supportingContent.dataset.hideAfterCompletion === "true") {
            supportingContent.hidden = isCompleted;
        }
        setText(
            "public-innings-summary",
            battingTeamId
                ? `${battingTeamId === homeTeamId ? homeTeamName : awayTeamName} batting · ${bowlingTeamId === homeTeamId ? homeTeamName : awayTeamName} bowling`
                : "Lineup not set yet"
        );
        const inningsDetails = document.getElementById("public-innings-details");
        if (inningsDetails) {
            inningsDetails.textContent = battingTeamId
                ? `Innings ${state.innings_number || 1} of 2 · ${state.overs_limit || 20} overs · ${battingStats.wickets || 0}/${state.max_wickets || 10} wickets${state.target ? ` · Target ${state.target}` : ""}${state.innings_complete ? " · Innings complete" : ""}`
                : "Two innings · set the batting lineup to begin";
        }
        setText("public-over-progress", `Over ${overNumber} · ${overBalls.length}/6 balls`);
        setText(
            "public-over-pending",
            overBalls.length === 6
                ? "Over complete"
                : `${6 - overBalls.length} balls pending in this over`
        );
        const extrasElement = document.getElementById("public-over-extras");
        const extras = data.current_over_extras || [];
        extrasElement.replaceChildren();
        extrasElement.hidden = extras.length === 0;
        if (extras.length) {
            const label = document.createElement("span");
            label.textContent = "Extras:";
            extrasElement.appendChild(label);
            extras.forEach(extra => {
                const marker = document.createElement("b");
                marker.textContent = extra;
                extrasElement.appendChild(marker);
            });
        }
        formatBatter(state.striker_id, names, batterScores, "public-striker-name", "public-striker-figures");
        formatBatter(state.non_striker_id, names, batterScores, "public-non-striker-name", "public-non-striker-figures");
        setText("public-bowler-name", names[String(state.bowler_id)] || "Bowler not selected");
        const bowlerOvers = `${Math.floor((bowlerStats.balls || 0) / 6)}.${(bowlerStats.balls || 0) % 6}`;
        const bowlerEconomy = bowlerStats.economy === undefined
            ? (bowlerStats.balls ? (bowlerStats.runs_conceded || 0) / (bowlerStats.balls / 6) : 0)
            : bowlerStats.economy;
        setText(
            "public-bowler-figures",
            names[String(state.bowler_id)]
                ? `${bowlerOvers} overs · ${bowlerStats.wickets || 0} wickets · ${bowlerStats.runs_conceded || 0} runs · Econ ${Number(bowlerEconomy).toFixed(2)}`
                : ""
        );
        renderScorecard(state, names);
        return data;
    }

    window.refreshCricketScoreboard = refreshPublicScore;
    if (!document.querySelector(".scoring-match-page")) {
        refreshPublicScore().catch(error => console.error("Could not refresh the public score:", error));
        window.setInterval(
            () => refreshPublicScore().catch(error => console.error("Could not refresh the public score:", error)),
            2000
        );
    }
})();
