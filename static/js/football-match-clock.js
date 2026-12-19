(() => {
    const clock = document.querySelector("[data-football-clock]");
    if (!clock) {
        return;
    }

    const display = clock.querySelector("[data-football-clock-display]");
    const phaseDisplay = clock.querySelector("[data-football-clock-phase]");
    const statusPill = clock.querySelector("[data-match-status-pill]");
    const endedNote = clock.querySelector("[data-football-ended-note]");
    const homeScore = clock.querySelector("[data-football-home-score]");
    const awayScore = clock.querySelector("[data-football-away-score]");
    const eventList = document.getElementById("football-match-event-list");
    const phaseLabels = {
        first_half: "First half",
        half_time: "Half-time",
        second_half: "Second half",
        full_time: "Full-time"
    };
    let elapsedSeconds = Number(clock.dataset.elapsedSeconds || 0);
    let running = clock.dataset.clockRunning === "true";
    let lastUpdatedAt = Date.now();

    function renderTimeline(events) {
        if (!eventList) {
            return;
        }
        eventList.replaceChildren();
        if (!events.length) {
            const empty = document.createElement("p");
            empty.className = "football-match-empty";
            empty.textContent = "No match events have been recorded yet.";
            eventList.appendChild(empty);
            return;
        }

        events.forEach(event => {
            const item = document.createElement("article");
            item.className = "football-match-event";
            const time = document.createElement("time");
            const date = new Date(event.created_at);
            time.textContent = Number.isNaN(date.getTime())
                ? ""
                : date.toLocaleString([], {
                    month: "short",
                    day: "2-digit",
                    hour: "2-digit",
                    minute: "2-digit"
                });
            const content = document.createElement("div");
            const label = document.createElement("strong");
            label.textContent = event.label;
            const description = document.createElement("p");
            description.textContent = [
                event.team,
                event.description
            ].filter(Boolean).join(" · ");
            content.append(label, description);
            item.append(time, content);
            eventList.appendChild(item);
        });
    }

    function renderClock() {
        const elapsed = elapsedSeconds + (running
            ? Math.floor((Date.now() - lastUpdatedAt) / 1000)
            : 0);
        const minutes = Math.floor(elapsed / 60);
        const seconds = elapsed % 60;
        display.textContent = `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    }

    function updateClock(data) {
        const state = data.football_clock;
        if (!state) {
            return;
        }
        elapsedSeconds = Number(state.elapsed_seconds || 0);
        running = Boolean(state.running);
        lastUpdatedAt = Date.now();
        if (phaseDisplay) {
            phaseDisplay.textContent = phaseLabels[state.phase] || "First half";
        }
        if (homeScore) {
            homeScore.textContent = data.home_score;
        }
        if (awayScore) {
            awayScore.textContent = data.away_score;
        }
        const ended = data.status === "completed" || state.phase === "full_time";
        if (statusPill) {
            statusPill.textContent = ended ? "Ended" : data.status_display;
            statusPill.classList.toggle("is-ended", ended);
            statusPill.classList.toggle("is-live", !ended && data.status === "live");
        }
        if (endedNote) {
            endedNote.hidden = !ended;
            endedNote.textContent = data.status === "completed"
                ? "Final result recorded."
                : "Match ended at full-time. The official result is still pending.";
        }
        renderTimeline(data.football_timeline || []);
        renderClock();
    }

    async function refreshClock() {
        const response = await fetch(clock.dataset.scoreUrl, {
            headers: { "Accept": "application/json" },
            credentials: "same-origin"
        });
        if (!response.ok) {
            throw new Error(`Football clock refresh failed with status ${response.status}`);
        }
        updateClock(await response.json());
    }

    renderClock();
    window.setInterval(renderClock, 1000);
    refreshClock().catch(error => {
        console.error("Could not load the latest football clock:", error);
    });
    window.setInterval(() => {
        refreshClock().catch(error => {
            console.error("Could not refresh the football clock:", error);
        });
    }, 4000);
})();
