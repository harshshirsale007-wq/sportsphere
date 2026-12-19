(() => {
    const dialog = document.getElementById("site-confirm-dialog");
    if (!dialog) {
        return;
    }

    const message = dialog.querySelector("[data-confirm-message]");
    const title = dialog.querySelector("#site-confirm-title");
    const label = dialog.querySelector(".site-confirm-dialog-label");
    const acceptButton = dialog.querySelector("[data-confirm-accept]");
    const cancelButton = dialog.querySelector("[data-confirm-cancel]");
    let resolveConfirmation = null;
    let confirmationQueue = Promise.resolve();
    const approvedForms = new WeakSet();

    function finishConfirmation(accepted) {
        if (!resolveConfirmation) {
            return;
        }
        const resolve = resolveConfirmation;
        resolveConfirmation = null;
        if (dialog.open) {
            dialog.close();
        }
        resolve(accepted);
    }

    function showDialog(text, options) {
        const result = confirmationQueue.then(() => new Promise(resolve => {
            message.textContent = text;
            title.textContent = options.title;
            label.textContent = options.label;
            acceptButton.textContent = options.acceptLabel;
            cancelButton.hidden = !options.confirmation;
            dialog.classList.toggle("is-message", !options.confirmation);
            resolveConfirmation = resolve;
            dialog.showModal();
            (options.confirmation ? cancelButton : acceptButton).focus();
        }));
        confirmationQueue = result.then(() => undefined, () => undefined);
        return result;
    }

    window.showSiteConfirmation = text => showDialog(text, {
        title: "Are you sure?",
        label: "Confirm action",
        acceptLabel: "Continue",
        confirmation: true
    });

    window.showSiteMessage = text => showDialog(text, {
        title: "Message",
        label: "SportSphere",
        acceptLabel: "Close",
        confirmation: false
    });

    acceptButton.addEventListener("click", () => finishConfirmation(true));
    cancelButton.addEventListener("click", () => finishConfirmation(false));
    dialog.addEventListener("cancel", () => {
        if (resolveConfirmation) {
            const resolve = resolveConfirmation;
            resolveConfirmation = null;
            resolve(false);
        }
    });

    document.querySelectorAll("[data-site-flash]").forEach(element => {
        const text = element.textContent.trim();
        if (text) {
            element.hidden = true;
            window.showSiteMessage(text);
        }
    });

    document.addEventListener("submit", event => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement) || !form.hasAttribute("data-confirm")) {
            return;
        }
        if (approvedForms.has(form)) {
            approvedForms.delete(form);
            return;
        }

        event.preventDefault();
        const submitter = event.submitter;
        window.showSiteConfirmation(form.dataset.confirm).then(accepted => {
            if (!accepted) {
                return;
            }
            approvedForms.add(form);
            if (submitter && submitter.form === form) {
                form.requestSubmit(submitter);
            } else {
                form.requestSubmit();
            }
        });
    }, true);
})();
