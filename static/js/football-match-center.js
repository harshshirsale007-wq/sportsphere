(() => {
    const matchTabs = document.querySelector("[data-match-tabs]");
    if (!matchTabs) {
        return;
    }

    const tabs = [...matchTabs.querySelectorAll("[data-match-tab]")];
    const panels = [...matchTabs.querySelectorAll("[data-match-panel]")];

    function selectTab(selectedTab, moveFocus) {
        tabs.forEach(tab => {
            const selected = tab === selectedTab;
            tab.setAttribute("aria-selected", String(selected));
            tab.tabIndex = selected ? 0 : -1;
        });
        panels.forEach(panel => {
            panel.hidden = panel.dataset.matchPanel !== selectedTab.dataset.matchTab;
        });
        if (moveFocus) {
            selectedTab.focus();
        }
    }

    tabs.forEach((tab, index) => {
        tab.addEventListener("click", () => selectTab(tab, false));
        tab.addEventListener("keydown", event => {
            let nextIndex;
            if (event.key === "ArrowRight") {
                nextIndex = (index + 1) % tabs.length;
            } else if (event.key === "ArrowLeft") {
                nextIndex = (index - 1 + tabs.length) % tabs.length;
            } else if (event.key === "Home") {
                nextIndex = 0;
            } else if (event.key === "End") {
                nextIndex = tabs.length - 1;
            } else {
                return;
            }
            event.preventDefault();
            selectTab(tabs[nextIndex], true);
        });
    });
})();
