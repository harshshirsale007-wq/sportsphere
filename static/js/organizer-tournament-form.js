document.addEventListener("DOMContentLoaded", () => {
    const form = document.querySelector("[data-tournament-form]");
    if (!form) {
        return;
    }

    const startDate = form.querySelector('[name="start_date"]');
    const endDate = form.querySelector('[name="end_date"]');
    const registrationDeadline = form.querySelector('[name="registration_deadline"]');
    const dateHint = form.querySelector("[data-date-hint]");
    const sportInputs = Array.from(form.querySelectorAll('[name="sports"]'));
    const sportSettingRows = Array.from(form.querySelectorAll("[data-sport-setting-row]"));
    const formatSelect = form.querySelector('[name="format"]');
    const formatDescription = form.querySelector("[data-format-description]");
    const submitButton = form.querySelector("[data-submit-button]");
    const submitLabel = form.querySelector("[data-submit-label]");
    const submitStatus = form.querySelector("[data-submit-status]");
    let isSubmitting = false;

    const formatDescriptions = {
        league: "Teams compete in a league schedule, with standings tracking their results.",
        round_robin: "Every team plays the other teams in the group or competition.",
        knockout: "Teams are eliminated after a loss until a champion is decided.",
        group_knockout: "Teams play group matches first, followed by a knockout stage.",
    };

    const updateDates = () => {
        const start = startDate.value;
        endDate.min = start;
        registrationDeadline.max = start;

        const endIsInvalid = Boolean(start && endDate.value && endDate.value < start);
        const deadlineIsInvalid = Boolean(
            start && registrationDeadline.value && registrationDeadline.value > start
        );
        endDate.setCustomValidity(
            endIsInvalid ? "The end date cannot be before the start date." : ""
        );
        registrationDeadline.setCustomValidity(
            deadlineIsInvalid
                ? "Registration must close on or before the tournament start date."
                : ""
        );

        if (dateHint) {
            if (endIsInvalid) {
                dateHint.textContent = "Choose an end date on or after the start date.";
                dateHint.classList.add("is-error");
            } else if (deadlineIsInvalid) {
                dateHint.textContent = "Choose a registration deadline on or before the start date.";
                dateHint.classList.add("is-error");
            } else {
                dateHint.textContent = "Registration must close on or before the tournament start date.";
                dateHint.classList.remove("is-error");
            }
        }
    };

    const updateFormatDescription = () => {
        if (formatDescription) {
            formatDescription.textContent =
                formatDescriptions[formatSelect.value] ||
                "Choose a format to see how the competition is organized.";
        }
    };

    const updateSportValidation = () => {
        const checkedSports = sportInputs.filter((input) => input.checked);
        sportInputs.forEach((input) => input.setCustomValidity(""));
        sportSettingRows.forEach((row) => {
            row.hidden = !checkedSports.some((input) => input.value === row.dataset.sportSettingRow);
        });

        if (form.dataset.sportMode === "multi_sport" && checkedSports.length < 2 && sportInputs.length) {
            sportInputs[0].setCustomValidity("Select at least two sports for a multi-sport tournament.");
        } else if (form.dataset.sportMode === "single_sport" && checkedSports.length !== 1 && sportInputs.length) {
            sportInputs[0].setCustomValidity("Select exactly one sport for this tournament.");
        }
    };

    [startDate, endDate, registrationDeadline].forEach((field) => {
        field.addEventListener("input", updateDates);
        field.addEventListener("change", updateDates);
    });
    sportInputs.forEach((input) => input.addEventListener("change", updateSportValidation));
    formatSelect.addEventListener("change", updateFormatDescription);

    updateDates();
    updateFormatDescription();
    updateSportValidation();

    form.addEventListener("submit", (event) => {
        updateDates();
        updateSportValidation();

        if (isSubmitting) {
            event.preventDefault();
            return;
        }

        if (!form.checkValidity()) {
            event.preventDefault();
            form.reportValidity();
            return;
        }

        isSubmitting = true;
        if (submitButton) submitButton.disabled = true;
        if (submitLabel) submitLabel.textContent = "Creating...";
        if (submitStatus) submitStatus.textContent = "Saving tournament. Please wait.";
    });
});
