(() => {
    const dragThreshold = 6;
    let drag = null;
    let suppressClickIn = null;

    // Gradio may remove the row when it is closed and create it again later.
    function optionsRow(event) {
        return event.target.closest?.("#quick-scroll");
    }

    document.addEventListener("wheel", (event) => {
        const row = optionsRow(event);
        if (!row || !event.deltaY || event.deltaX || event.shiftKey ||
            event.ctrlKey || event.metaKey || event.defaultPrevented || !event.cancelable) {
            return;
        }

        const before = row.scrollLeft;
        const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? row.clientWidth : 1;
        row.scrollLeft += event.deltaY * unit;
        if (row.scrollLeft !== before) {
            event.preventDefault();
        }
    }, { passive: false });

    function endDrag(event) {
        if (!drag || event.pointerId !== drag.id) {
            return;
        }
        if (drag.active) {
            drag.row.classList.remove("is-dragging");
            if (event.type === "pointerup") {
                suppressClickIn = drag.row;
            }
        }
        drag = null;
    }

    document.addEventListener("pointerdown", (event) => {
        if (!event.isPrimary) {
            return;
        }
        suppressClickIn = null;
        if (event.pointerType !== "mouse" || event.button !== 0) {
            return;
        }
        const row = optionsRow(event);
        if (row && row.scrollWidth > row.clientWidth) {
            drag = {
                row,
                id: event.pointerId,
                x: event.clientX,
                scrollLeft: row.scrollLeft,
                active: false,
            };
        }
    });

    document.addEventListener("pointermove", (event) => {
        if (!drag || event.pointerId !== drag.id) {
            return;
        }
        if (!drag.row.isConnected || !(event.buttons & 1)) {
            endDrag(event);
            return;
        }
        const distance = event.clientX - drag.x;
        if (!drag.active) {
            if (Math.abs(distance) < dragThreshold) {
                return;
            }
            drag.active = true;
            drag.row.setPointerCapture(event.pointerId);
            drag.row.classList.add("is-dragging");
        }
        drag.row.scrollLeft = drag.scrollLeft - distance;
        event.preventDefault();
    });

    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
        document.addEventListener(type, endDrag);
    }

    document.addEventListener("click", (event) => {
        if (suppressClickIn && event.detail > 0 && optionsRow(event) === suppressClickIn) {
            suppressClickIn = null;
            event.preventDefault();
            event.stopImmediatePropagation();
        }
    }, true);
})();
