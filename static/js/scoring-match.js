(() => {
    const page = document.getElementById("scoring-match");
    const toast = document.getElementById("scoring-toast");
    if (!page || !toast) {
        return;
    }
    const toastMessage = toast.querySelector("[data-toast-message]");

    let toastTimer;
    let lastCricketSelection;
    let footballClockElapsed = 0;
    let footballClockRunning = false;
    let footballClockUpdatedAt = Date.now();

    function renderFootballClock() {
        const display = document.querySelector("[data-football-clock-display]");
        if (!display) {
            return;
        }
        const elapsed = footballClockElapsed + (footballClockRunning
            ? Math.floor((Date.now() - footballClockUpdatedAt) / 1000)
            : 0);
        const minutes = Math.floor(elapsed / 60);
        const seconds = elapsed % 60;
        display.textContent = `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    }

    function updateFootballClock(data) {
        const state = data.football_clock;
        if (!state) {
            return;
        }
        footballClockElapsed = Number(state.elapsed_seconds || 0);
        footballClockRunning = Boolean(state.running);
        footballClockUpdatedAt = Date.now();
        renderFootballClock();

        const phaseLabels = {
            first_half: "First half",
            half_time: "Half-time",
            second_half: "Second half",
            full_time: "Full-time"
        };
        const phaseDisplay = document.querySelector("[data-football-clock-phase]");
        if (phaseDisplay) {
            phaseDisplay.textContent = phaseLabels[state.phase] || "First half";
        }
        document.querySelectorAll("[data-football-clock-action]").forEach(button => {
            const action = button.dataset.footballClockAction;
            const activePeriod = ["first_half", "second_half"].includes(state.phase);
            const visibleForState = {
                pause: data.status === "live" && activePeriod && state.running,
                resume: data.status === "live" && activePeriod && !state.running,
                half_time: data.status === "live" && state.phase === "first_half",
                second_half: data.status === "live" && state.phase === "half_time",
                full_time: data.status === "live" && state.phase === "second_half"
            }[action];
            button.hidden = !visibleForState;
        });
        document.querySelectorAll(".scoring-score-form").forEach(scoreForm => {
            scoreForm.hidden = !data.can_record_football_goal;
        });
        const goalLockNotice = document.querySelector("[data-football-goal-lock-notice]");
        if (goalLockNotice) {
            goalLockNotice.hidden = Boolean(data.can_record_football_goal);
            goalLockNotice.textContent = data.football_goal_lock_message || "";
        }
    }

    function showToast(message, isError) {
        window.clearTimeout(toastTimer);
        toastMessage.textContent = message;
        toast.classList.toggle("is-error", Boolean(isError));
        toast.classList.add("is-visible");
        toastTimer = window.setTimeout(() => {
            toast.classList.remove("is-visible");
        }, 3200);
    }

    function showSuccessToast(form, message) {
        if (!form.matches(".scoring-score-form, #cricket-lineup-setup")) {
            showToast(message, false);
        }
    }

    function actionLabel(action) {
        const labels = {
            run_0: "Dot ball",
            run_1: "1 run",
            run_2: "2 runs",
            run_3: "3 runs",
            run_4: "Four",
            run_6: "Six",
            wide: "Wide",
            no_ball: "No ball",
            bye: "Bye",
            leg_bye: "Leg bye",
            wicket: "Wicket",
            add_point: "Point added",
            undo: "Score corrected"
        };
        return labels[action] || action.replace(/_/g, " ").replace(/\b\w/g, character => character.toUpperCase());
    }

    function eventLabel(event) {
        if (event.action === "wicket" && event.wicket_type) {
            return `Wicket · ${actionLabel(event.wicket_type)}`;
        }
        if (["wide", "no_ball", "bye", "leg_bye"].includes(event.action)) {
            return `${actionLabel(event.action)} +${event.runs || 0}`;
        }
        if (event.scorer_name && event.goal_minute) {
            return `${event.sport_event || "Goal"} · ${event.scorer_name} ${event.goal_minute}'`;
        }
        return event.sport_event || actionLabel(event.action);
    }

    function updateActionHistory(events) {
        const history = document.getElementById("scoring-action-history");
        if (!history) {
            return;
        }
        history.replaceChildren();
        if (!events.length) {
            const empty = document.createElement("p");
            empty.className = "scoring-history-empty";
            empty.textContent = "No scoring actions yet.";
            history.appendChild(empty);
            return;
        }

        events.slice(0, 12).forEach(event => {
            const item = document.createElement("div");
            item.className = "scoring-history-item";
            const action = document.createElement("span");
            action.className = "scoring-history-action";
            action.textContent = event.is_correction
                ? `Correction · ${event.correction_sport_event || (event.correction_wicket_type ? `Wicket · ${actionLabel(event.correction_wicket_type)}` : actionLabel(event.correction_action || "score"))}`
                : event.was_corrected
                    ? `${eventLabel(event)} · corrected`
                    : eventLabel(event);
            const team = document.createElement("span");
            team.className = "scoring-history-team";
            team.textContent = event.is_correction
                ? `Undid ${event.correction_team || event.team || "latest scoring action"}`
                : event.team || "Match event";
            const time = document.createElement("time");
            const date = new Date(event.created_at);
            time.textContent = Number.isNaN(date.getTime())
                ? ""
                : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
            item.append(action, team, time);
            history.appendChild(item);
        });
    }

    function updatePlainScore(id, value) {
        const element = document.getElementById(id);
        if (!element || element.textContent === String(value)) {
            return;
        }
        element.classList.remove("score-updated");
        void element.offsetWidth;
        element.textContent = value;
        element.classList.add("score-updated");
    }

    function updateFootballResult(data, footballFinished) {
        if (page.dataset.sport !== "football") {
            return { winnerName: "", hasWinner: false };
        }

        const homeScore = Number(data.home_score || 0);
        const awayScore = Number(data.away_score || 0);
        const homeIsAhead = homeScore > awayScore;
        const awayIsAhead = awayScore > homeScore;
        const hasWinner = footballFinished && (
            Boolean(data.winner) || homeIsAhead || awayIsAhead
        );
        const winnerName = data.winner || (
            homeIsAhead
                ? page.dataset.homeTeamName
                : awayIsAhead
                    ? page.dataset.awayTeamName
                    : ""
        );
        const isOfficial = data.status === "completed";
        const result = document.querySelector("[data-football-result]");

        if (result) {
            result.hidden = !footballFinished;
            result.classList.toggle("has-winner", hasWinner);
            result.dataset.matchWinner = String(hasWinner);

            const label = result.querySelector("[data-football-result-label]");
            const message = result.querySelector("[data-football-result-message]");
            if (label) {
                label.textContent = hasWinner
                    ? isOfficial
                        ? "Full-time winner"
                        : "Full-time leader · official result pending"
                    : isOfficial
                        ? "Full-time result"
                        : "Full-time · official result pending";
            }
            if (message) {
                message.textContent = hasWinner
                    ? isOfficial
                        ? `${winnerName} wins!`
                        : `${winnerName} leads at full-time`
                    : isOfficial
                        ? "Match drawn"
                        : "Level at full-time";
            }
        }

        document.querySelectorAll("[data-football-team]").forEach(team => {
            const isWinner = hasWinner && (
                (team.dataset.footballTeam === "home" && homeIsAhead) ||
                (team.dataset.footballTeam === "away" && awayIsAhead)
            );
            team.classList.toggle("is-winner", isWinner);
            const badge = team.querySelector("[data-football-winner-badge]");
            if (badge) {
                badge.hidden = !isWinner;
                badge.textContent = isOfficial ? "Winner" : "Leading";
            }
        });

        return { winnerName, hasWinner };
    }

    async function refreshMatchData() {
        const response = await fetch(page.dataset.scoreUrl, {
            headers: { "Accept": "application/json" },
            credentials: "same-origin"
        });
        if (!response.ok) {
            throw new Error(`Score refresh failed with status ${response.status}`);
        }
        const data = await response.json();
        updateFootballClock(data);
        const setState = data.set_sport_state;
        if (setState) {
            if (page.dataset.sport === "tennis") {
                const current = setState.current || {};
                updatePlainScore("set-home-games", current.home_games || 0);
                updatePlainScore("set-away-games", current.away_games || 0);
                updatePlainScore("sets-score", `${setState.sets_home || 0}–${setState.sets_away || 0}`);
            } else {
                const current = setState.current || {};
                updatePlainScore("set-home-points", current.home || 0);
                updatePlainScore("set-away-points", current.away || 0);
                updatePlainScore("sets-score", `${setState.sets_home || 0}–${setState.sets_away || 0}`);
            }
        }
        if (data.basketball_state) {
            const periodElement = document.getElementById("basketball-period");
            if (periodElement) {
                periodElement.textContent = data.basketball_state.overtime
                    ? `Overtime ${data.basketball_state.overtime}`
                    : `Quarter ${data.basketball_state.period || 1}`;
            }
        }

        const footballFinished = page.dataset.sport === "football" &&
            (data.status === "completed" ||
                (data.football_clock && data.football_clock.phase === "full_time"));
        const footballResult = updateFootballResult(data, footballFinished);
        const statusElement = document.getElementById("match-status");
        const resultDisplay = footballFinished
            ? data.status === "completed" && data.winner
                ? `Winner: ${data.winner}`
                : "Ended"
            : data.status === "completed" && data.winner
                ? `Winner: ${data.winner}`
                : page.dataset.sport === "football" && data.status === "live"
                    ? "LIVE"
                    : data.status_display;
        if (statusElement && data.status) {
            statusElement.textContent = resultDisplay;
            statusElement.dataset.matchWinner = String(
                page.dataset.sport === "football"
                    ? footballResult.hasWinner
                    : Boolean(data.winner)
            );
            ["scheduled", "live", "completed", "postponed", "cancelled"].forEach(status => {
                statusElement.classList.remove(`status-${status}`);
            });
            statusElement.classList.add(`status-${footballFinished ? "completed" : data.status}`);
        }
        const dashboardTools = document.getElementById("scoring-dashboard-tools");
        if (dashboardTools) {
            dashboardTools.hidden = data.status === "completed";
        }
        if (
            (page.dataset.sport === "football"
                ? footballFinished && footballResult.hasWinner
                : data.status === "completed" && data.winner) &&
            window.celebrateMatchWinner
        ) {
            window.celebrateMatchWinner();
        }
        document.querySelectorAll("[data-match-action]").forEach(button => {
            const action = button.dataset.matchAction;
            const visibleForStatus = {
                start: data.status === "scheduled",
                pause: data.status === "live",
                resume: data.status === "postponed",
                restart: ["live", "postponed"].includes(data.status)
            }[action];
            button.hidden = !visibleForStatus;
            const disabled = action === "start" && !data.can_start_match;
            button.disabled = disabled;
            button.setAttribute("aria-disabled", String(disabled));
        });
        const undoButton = document.querySelector("[data-score-action='undo']");
        if (undoButton) {
            undoButton.hidden = !data.can_undo;
        }

        if (page.dataset.sport === "cricket" && window.refreshCricketScoreboard) {
            await window.refreshCricketScoreboard(data);
            const state = data.sport_state && data.sport_state.cricket
                ? data.sport_state.cricket
                : {};
            const battingStats = String(state.batting_team_id) === page.dataset.homeTeamId
                ? data.home_statistics || {}
                : data.away_statistics || {};
            const legalBalls = Number(battingStats.balls || 0);
            const awaitingBowler = Boolean(
                legalBalls &&
                legalBalls % 6 === 0 &&
                String(state.last_over_bowler_id || "") === String(state.bowler_id || "") &&
                !state.innings_complete
            );
            state.awaiting_bowler = awaitingBowler;
            const battingTeamSelect = document.getElementById("batting-team");
            if (battingTeamSelect) {
                const selectionSignature = [
                    state.batting_team_id || "",
                    state.striker_id || "",
                    state.non_striker_id || "",
                    state.bowler_id || "",
                    state.awaiting_batter ? "awaiting-batter" : "",
                    state.awaiting_batter_id || "",
                    awaitingBowler ? "awaiting-bowler" : ""
                ].join(":");
                if (selectionSignature !== lastCricketSelection) {
                    if (state.batting_team_id) {
                        const nextBattingTeam = String(state.batting_team_id);
                        if (battingTeamSelect.value !== nextBattingTeam) {
                            battingTeamSelect.value = nextBattingTeam;
                            battingTeamSelect.dispatchEvent(new Event("change"));
                        }
                    }
                    [
                        ["striker", state.striker_id],
                        ["non-striker", state.non_striker_id],
                        ["bowler", state.bowler_id]
                    ].forEach(([id, playerId]) => {
                        const select = document.getElementById(id);
                        if (select) {
                            select.value = playerId ? String(playerId) : "";
                        }
                    });
                    if (window.updateScoringPlayerOptions) {
                        window.updateScoringPlayerOptions(state);
                    }
                    const dismissedSelect = document.getElementById("dismissed-batter");
                    if (dismissedSelect) {
                        dismissedSelect.options[0].value = state.striker_id ? String(state.striker_id) : "";
                        dismissedSelect.options[1].value = state.non_striker_id ? String(state.non_striker_id) : "";
                        dismissedSelect.value = dismissedSelect.options[0].value;
                    }
                    lastCricketSelection = selectionSignature;
                    const needsBatter = Boolean(state.awaiting_batter && !state.innings_complete);
                    const lineupPrompt = document.getElementById("cricket-lineup-prompt");
                    if (lineupPrompt) {
                        lineupPrompt.hidden = !needsBatter && !awaitingBowler;
                        lineupPrompt.textContent = needsBatter && awaitingBowler
                            ? "A batter is out and the over is complete. Choose an incoming batter and the next bowler, then save the lineup."
                            : needsBatter
                                ? "A batter is out. Choose an incoming batter from the batting team, then save the lineup."
                                : awaitingBowler
                                    ? "The over is complete. Select a different bowler, then save the lineup."
                                    : "";
                    }
                    if (needsBatter) {
                        const incomingBatterSelect =
                            String(state.awaiting_batter_id || "") === String(state.non_striker_id || "")
                                ? document.getElementById("non-striker")
                                : document.getElementById("striker");
                        if (incomingBatterSelect) {
                            incomingBatterSelect.focus();
                        }
                    } else if (awaitingBowler) {
                        const bowlerSelect = document.getElementById("bowler");
                        if (bowlerSelect) {
                            bowlerSelect.focus();
                        }
                    } else if (lineupPrompt) {
                        lineupPrompt.hidden = true;
                    }
                }
            }
            const striker = String(state.striker_id || "");
            const batterIsOut = Boolean(
                (state.batter_scores || {})[striker] &&
                state.batter_scores[striker].out
            );
            const canScore = Boolean(
                state.batting_team_id &&
                state.striker_id &&
                state.non_striker_id &&
                state.bowler_id &&
                !batterIsOut &&
                !state.awaiting_batter &&
                !awaitingBowler &&
                !state.innings_complete
            );
            const teamInput = document.getElementById("scoring-team-id");
            if (teamInput) {
                teamInput.value = state.batting_team_id || "";
            }
            const overs = Number(state.overs_limit || 20);
            const bowlerOverCap = document.getElementById("bowler-over-cap");
            if (bowlerOverCap) {
                bowlerOverCap.textContent = String(Math.max(1, Math.ceil(overs / 5)));
            }
            const inningsDetails = document.getElementById("public-innings-details");
            if (inningsDetails) {
                inningsDetails.textContent = state.batting_team_id
                    ? `Innings ${state.innings_number || 1} of 2 · ${overs} overs · ${battingStats.wickets || 0}/${state.max_wickets || 10} wickets${state.target ? ` · Target ${state.target}` : ""}${state.innings_complete ? " · Innings complete" : ""}`
                    : "Two innings · set the batting lineup to begin";
            }
            const inningsNotice = document.getElementById("scoring-innings-notice");
            if (inningsNotice) {
                inningsNotice.hidden = !state.innings_complete;
                inningsNotice.textContent = Number(state.innings_number || 1) === 2
                    ? "The chase is complete or the innings limit is reached. Ask the organizer to submit the official result."
                    : "This innings is complete. Start the second innings.";
            }
            const secondInningsButton = document.getElementById("start-second-innings");
            if (secondInningsButton) {
                const canStartSecond = Number(state.innings_number || 1) === 1 && Boolean(state.innings_complete);
                secondInningsButton.hidden = !canStartSecond;
                secondInningsButton.disabled = !canStartSecond;
            }
            document.querySelectorAll(".scoring-action-buttons button[name='action']").forEach(button => {
                if (button.value === "start_second_innings") {
                    button.disabled = Number(state.innings_number || 1) !== 1 || !state.innings_complete;
                } else if (button.value !== "undo") {
                    button.disabled = !canScore;
                }
            });
        } else {
            updatePlainScore("home-score", data.home_score);
            updatePlainScore("away-score", data.away_score);
            updatePlainScore("home-aside", data.home_score);
            updatePlainScore("away-aside", data.away_score);
            const status = document.getElementById("match-status");
            const statusCopy = document.getElementById("status-copy");
            if (status) {
                status.textContent = resultDisplay;
            }
            if (statusCopy) {
                statusCopy.textContent = resultDisplay;
            }
        }
        updateActionHistory(data.events || []);
    }

    async function submitForm(form, submitter) {
        const formData = new FormData(form);
        const formUrl = form.getAttribute("action") || window.location.href;
        if (submitter && submitter.name) {
            formData.set(submitter.name, submitter.value);
        }
        const buttons = [...form.querySelectorAll("button")];
        const originalDisabled = buttons.map(button => button.disabled);
        let shouldRefresh = false;
        buttons.forEach(button => {
            button.disabled = true;
        });
        form.classList.add("is-submitting");
        form.setAttribute("aria-busy", "true");

        try {
            const csrfInput = form.querySelector("[name='csrfmiddlewaretoken']");
            const headers = {
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest"
            };
            if (csrfInput) {
                headers["X-CSRFToken"] = csrfInput.value;
            }
            const response = await fetch(formUrl, {
                method: "POST",
                body: formData,
                headers,
                credentials: "same-origin"
            });
            const contentType = response.headers.get("content-type") || "";
            if (!contentType.includes("application/json")) {
                if (response.redirected && /\/login(?:\/|$)/.test(new URL(response.url).pathname)) {
                    showToast("Your scoring session expired. Sign in again.", true);
                    return;
                }
                if (response.status === 403) {
                    showToast("Security check failed. Refresh the page and try again.", true);
                    return;
                }
                if (response.redirected && new URL(response.url).pathname === new URL(formUrl).pathname) {
                    showSuccessToast(form, "Score saved.");
                    shouldRefresh = true;
                    return;
                }
                if (response.status >= 500) {
                    showToast("The server could not save this action. Try again shortly.", true);
                    return;
                }
                throw new Error(`Unexpected server response (${response.status}).`);
            }
            const result = await response.json();
            const firstMessage = (result.messages || [])[0];
            if (!response.ok || !result.success) {
                showToast(
                    firstMessage ? firstMessage.text : "The update could not be completed.",
                    true
                );
                return;
            }
            showSuccessToast(form, firstMessage ? firstMessage.text : "Match updated.");
            shouldRefresh = true;
        } catch (error) {
            console.error("Could not submit the scoring action:", error);
            showToast("Could not update the match. Check your connection and try again.", true);
        } finally {
            buttons.forEach((button, index) => {
                button.disabled = originalDisabled[index];
            });
            form.classList.remove("is-submitting");
            form.removeAttribute("aria-busy");
        }
        if (shouldRefresh) {
            try {
                await refreshMatchData();
            } catch (error) {
                console.error("The action was saved, but the latest score could not be loaded:", error);
                showToast("Saved, but the scoreboard could not refresh. Try again shortly.", true);
            }
        }
    }

    document.querySelectorAll(".scoring-async-form").forEach(form => {
        if (form.classList.contains("scoring-score-form")) {
            form.addEventListener("keydown", event => {
                if (event.key === "Enter" &&
                    event.target instanceof Element &&
                    event.target.matches("input, select, textarea")) {
                    event.preventDefault();
                }
            });
        }
        form.addEventListener("submit", event => {
            const submitter = event.submitter || null;
            const confirmationMessage = submitter && submitter.value === "undo"
                ? "Undo the last scoring action? This correction will be recorded in the match history."
                : submitter && submitter.value === "restart"
                    ? "Restart this match? All scores, innings/player state, and scoring history will be cleared."
                    : null;
            if (confirmationMessage) {
                event.preventDefault();
                window.showSiteConfirmation(confirmationMessage).then(accepted => {
                    if (accepted) {
                        submitForm(form, submitter);
                    }
                });
                return;
            }
            event.preventDefault();
            submitForm(form, event.submitter || null);
        });
    });

    document.addEventListener("keydown", event => {
        if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) {
            return;
        }
        if (event.target instanceof Element &&
            event.target.closest("input, select, textarea, button, a, [contenteditable='true']")) {
            return;
        }
        const key = event.key.toLowerCase();
        const button = [...document.querySelectorAll(".scoring-action-buttons button[data-shortcut]")]
            .find(candidate => candidate.dataset.shortcut.toLowerCase() === key && !candidate.disabled && !candidate.hidden);
        if (button) {
            event.preventDefault();
            button.click();
        }
    });

    refreshMatchData().catch(error => {
        console.error("Could not load the latest match score:", error);
    });
    renderFootballClock();
    window.setInterval(renderFootballClock, 1000);
    window.setInterval(() => {
        refreshMatchData().catch(error => {
            console.error("Could not refresh the latest match score:", error);
        });
    }, 4000);
})();
