const board = element.querySelector(".tidy-layout");
let model;
let regionId;
let draft = [];
let selected;
let dragging;
let dirty = false;
let saving = false;
let identity;

function node(tag, text, className) {
    const child = document.createElement(tag);
    if (text) child.textContent = text;
    if (className) child.className = className;
    return child;
}

function resetDraft(id) {
    regionId = id;
    const region = model.regions.find(entry => entry.id === id);
    draft = region ? region.items.map(item => ({...item})) : [];
    selected = null;
    dragging = null;
    dirty = false;
}

function move(itemId, row, column) {
    const item = draft.find(entry => entry.id === itemId && !entry.locked);
    if (!item || saving) return;
    dirty ||= item.row !== row || item.column !== column;
    model.notice = null;
    item.row = row;
    item.column = column;
    selected = null;
    render();
    board.querySelector(`[data-cell="${row}-${column}"] button`).focus();
}

function render() {
    board.replaceChildren();
    if (!model.regions.length) {
        board.append(node("p", "有整理計畫後，就能在這裡調整物品的相對位置。"));
        return;
    }
    const toolbar = node("div", null, "layout-toolbar");
    const regionLabel = node("label", "區域");
    const picker = node("select");
    picker.disabled = saving;
    for (const region of model.regions) {
        const option = node("option", region.name);
        option.value = region.id;
        picker.append(option);
    }
    picker.value = regionId;
    regionLabel.append(picker);
    toolbar.append(regionLabel);
    const region = model.regions.find(entry => entry.id === regionId);
    const editable = draft.filter(item => !item.locked);
    const save = node("button", saving ? "儲存中…" : "儲存配置", "layout-save");
    save.type = "button";
    save.disabled = saving || !editable.length || (!dirty && !region.suggested);
    save.addEventListener("click", () => {
        saving = true;
        render();
        trigger("click", {draft: {
            session_id: model.session_id, region_id: regionId, revision: model.revision,
            plan_version: model.plan_version,
            placements: editable.map(({id, row, column}) => ({item_id: id, region_id: regionId, row, column})),
        }});
    });
    toolbar.append(save);
    if (dirty) {
        const cancel = node("button", "取消變更");
        cancel.type = "button";
        cancel.disabled = saving;
        cancel.addEventListener("click", () => { resetDraft(regionId); render(); });
        toolbar.append(cancel);
    }
    board.append(toolbar);
    const status = node("p", null, "layout-status");
    status.setAttribute("role", "status");
    status.textContent = model.notice || (dirty ? "有尚未儲存的變更。" :
        "拖曳物品，或先選物品再點選格子。下方靠近你。這是位置示意圖，實際容量需現場確認。");
    board.append(status);
    picker.addEventListener("change", () => {
        if (dirty) {
            picker.value = regionId;
            status.textContent = "請先儲存或取消本區域的變更。";
            return;
        }
        resetDraft(picker.value);
        render();
        board.querySelector("select").focus();
    });

    const grid = node("div", null, "layout-grid");
    model.cell_names.forEach((names, row) => names.forEach((name, column) => {
        const cell = node("div", null, "layout-cell");
        cell.dataset.cell = `${row}-${column}`;
        const target = node("button", name, "layout-cell-label");
        target.type = "button";
        target.setAttribute("aria-label", `移到${name}`);
        target.addEventListener("click", () => move(selected, row, column));
        cell.append(target);
        cell.addEventListener("dragover", event => {
            if (dragging && !saving) { event.preventDefault(); event.dataTransfer.dropEffect = "move"; }
        });
        cell.addEventListener("drop", event => {
            event.preventDefault();
            const itemId = dragging;
            dragging = null;
            move(itemId, row, column);
        });
        for (const item of draft.filter(entry => entry.row === row && entry.column === column)) {
            const chip = node("button", item.name, "layout-chip");
            chip.type = "button";
            chip.disabled = saving || item.locked;
            chip.draggable = !chip.disabled;
            chip.setAttribute("aria-pressed", String(item.id === selected));
            if (item.locked) {
                chip.textContent += " ✓";
                chip.setAttribute("aria-label", `${item.name}（已完成）`);
            }
            chip.addEventListener("click", () => {
                selected = selected === item.id ? null : item.id;
                grid.querySelectorAll(".layout-chip").forEach(other => other.setAttribute("aria-pressed", "false"));
                chip.setAttribute("aria-pressed", String(selected === item.id));
                status.textContent = selected ? `已選取${item.name}，請點選目標格子。` : "已取消選取。";
            });
            chip.addEventListener("dragstart", event => {
                dragging = item.id;
                event.dataTransfer.setData("text/plain", "tidy-item");
                event.dataTransfer.effectAllowed = "move";
            });
            chip.addEventListener("dragend", () => { dragging = null; });
            cell.append(chip);
        }
        grid.append(cell);
    }));
    board.append(grid);
    const unknown = draft.filter(item => item.row == null);
    if (unknown.length) board.append(node("p", `區域內位置未記錄：${unknown.map(item => item.name).join("、")}`));
}

function update() {
    const next = JSON.parse(props.value || '{"regions":[]}');
    const key = [next.session_id, next.plan_version, next.revision].join(":");
    const saved = next.saved && next.attempt !== model?.attempt;
    model = next;
    saving = false;
    if (saved || identity !== key || !model.regions.some(region => region.id === regionId)) {
        identity = key;
        resetDraft(model.regions.some(region => region.id === regionId) ? regionId : model.regions[0]?.id);
    }
    render();
}
watch("value", update);
update();
