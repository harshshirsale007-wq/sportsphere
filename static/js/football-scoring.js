(() => {
    document.querySelectorAll("[data-football-goal-form]").forEach(form => {
        const goalType = form.querySelector("[name='goal_type']");
        const scorer = form.querySelector("[name='scorer_id']");
        if (!goalType || !scorer) {
            return;
        }
        const scorerLabel = form.querySelector(`label[for='${scorer.id}']`);
        if (!scorerLabel) {
            return;
        }

        function updateScorerOptions() {
            const eligibleTeamId = goalType.value === "own_goal"
                ? form.dataset.opposingTeamId
                : form.dataset.creditedTeamId;
            const previouslySelected = scorer.value;
            [...scorer.options].forEach(option => {
                const unavailable = Boolean(
                    option.value && option.dataset.teamId !== eligibleTeamId
                );
                option.hidden = unavailable;
                option.disabled = unavailable;
            });
            if (previouslySelected && scorer.selectedOptions[0].disabled) {
                scorer.value = "";
            }
            scorerLabel.textContent = goalType.value === "own_goal"
                ? "Own goal by"
                : "Goal scorer";
        }

        goalType.addEventListener("change", updateScorerOptions);
        updateScorerOptions();
    });
})();
