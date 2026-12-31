/* Keep inputs bound to one source image even when names repeat. */
class MetadataReview {
    constructor(container, notice, maxFields) {
        this.container = container;
        this.notice = notice;
        this.maxFields = maxFields;
        this.clear();
    }

    clear() {
        this.rows = [];
        this.columns = new Map();
        this.controls = [];
        this.notice.hidden = true;
        this.notice.textContent = '';
        this.container.replaceChildren();
    }

    // Removed cells continue to count in the omission notice, but a bulk
    // change must not recreate them or erase corrections in retained cells.
    refresh() {
        for (const { checkbox, cells } of this.controls) {
            const present = cells.filter(cell => this.container.contains(cell.input));
            const count = present.filter(cell => !cell.input.disabled).length;
            checkbox.checked = count > 0 && count === present.length;
            checkbox.indeterminate = count > 0 && count < present.length;
            checkbox.disabled = !present.length ||
                (checkbox.checked && present.some(cell => cell.row.selected === 1));
        }
        const mixed = [];
        for (const [label, {cells}] of this.columns) {
            const count = cells.filter(({input}) => !input.disabled && this.container.contains(input)).length;
            if (count && count < cells.length) {
                mixed.push(label + ' (' + count + ' of ' + cells.length + ')');
            }
        }
        this.notice.textContent = mixed.length ? 'Partially selected fields: ' + mixed.join(', ') : '';
        this.notice.hidden = !mixed.length;
    }

    toggle(panel, heading, cells) {
        const item = document.createElement('label');
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        item.append(checkbox, heading);
        panel.append(item);
        this.controls.push({checkbox, cells});
        checkbox.addEventListener('change', () => {
            for (const {input, sync} of cells) {
                if (!this.container.contains(input)) continue;
                input.disabled = !checkbox.checked;
                sync();
            }
            this.refresh();
        });
    }

    layout(columns) {
        const panel = document.createElement('fieldset');
        panel.className = 'metadata-review-columns';
        const legend = document.createElement('legend');
        panel.append(legend);
        const groups = columns.map(({ label, value, source }) => {
            const heading = source === null ? 'Added value' : 'Column ' + (source + 1);
            const cells = [];
            this.toggle(panel, label || (heading + ': ' + value), cells);
            if (source === null) return {cells};
            const key = label || heading;
            if (!this.columns.has(key)) {
                this.columns.set(key, {cells: [], layouts: new Set(), named: Boolean(label)});
            }
            const group = this.columns.get(key);
            // Do not link unrelated positions or ambiguous duplicate labels.
            if (group.layouts.has(panel) || !label) group.named = false;
            group.layouts.add(panel);
            return {cells, group};
        });
        return {panel, legend, groups, count: 0};
    }

    show(rows) {
        this.clear();
        const fragment = document.createDocumentFragment();
        const layouts = new Map();
        for (const { img_id, filename, values, fields: labels = [], review, source_columns } of rows) {
            const columns = review
                ? review.map((column, i) => ({...column, source: i}))
                : values.map((value, i) => ({
                    label: labels[i] || '', value, include: true,
                    source: source_columns ? source_columns[i] : i
                }));
            const shape = JSON.stringify(columns.map(c => [c.label, c.include, c.source]));
            if (!layouts.has(shape)) layouts.set(shape, this.layout(columns));
            const layout = layouts.get(shape);
            const row = document.createElement('div');
            row.className = 'metadata-review-row';
            const name = document.createElement('strong');
            name.textContent = filename + ' [' + img_id + ']';
            const fields = document.createElement('div');
            fields.className = 'metadata-review-fields';
            const add = document.createElement('button');
            add.type = 'button';
            add.textContent = '+';
            add.title = 'Add value for image ' + img_id;
            add.setAttribute('aria-label', add.title);

            const record = { img_id, filename, fields };
            // Inputs: enabled fields. Output: consistent accessible labels and removal controls.
            const sync = () => {
                const count = fields.querySelectorAll('input:enabled').length;
                record.selected = count;
                add.disabled = fields.childElementCount >= this.maxFields;
                Array.from(fields.children).forEach((group, i) => {
                    const label = 'value ' + (i + 1) + ' for image ' + img_id;
                    group.firstElementChild.setAttribute('aria-label', label);
                    const remove = group.lastElementChild;
                    remove.title = 'Remove ' + label;
                    remove.setAttribute('aria-label', remove.title);
                    remove.disabled = group.firstElementChild.disabled || count === 1;
                });
            };
            // Inputs: source value and heading. Output: editable input attached to its image.
            const append = (value, label = '') => {
                const group = document.createElement('span');
                const input = document.createElement('input');
                input.type = 'text';
                input.value = value;
                input.dataset.field = label;
                if (label) input.title = label;
                input.spellcheck = false;
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.textContent = '\u2212';
                remove.addEventListener('click', () => {
                    group.remove();
                    sync();
                    this.refresh();
                });
                group.append(input, remove);
                fields.appendChild(group);
                return input;
            };
            columns.forEach(({value, label, include, source}, i) => {
                const input = append(value, label);
                input.disabled = !include;
                if (source !== null) input.dataset.source = String(source);
                const cell = {input, row: record, sync};
                const {cells, group} = layout.groups[i];
                cells.push(cell);
                if (group) group.cells.push(cell);
            });
            sync();
            add.addEventListener('click', () => {
                append('').focus();
                sync();
                this.refresh();
            });
            row.append(name, fields, add);
            layout.panel.appendChild(row);
            layout.count++;
            this.rows.push(record);
        }
        const shared = document.createElement('fieldset');
        shared.className = 'metadata-review-shared';
        const title = document.createElement('legend');
        title.textContent = 'Shared fields';
        shared.append(title);
        for (const [name, group] of this.columns) {
            if (group.named && group.layouts.size > 1) this.toggle(shared, name, group.cells);
        }
        if (shared.childElementCount > 1) fragment.append(shared);
        for (const { panel, count, legend } of layouts.values()) {
            legend.textContent = 'Columns for ' + count + (count === 1 ? ' image' : ' images');
            fragment.append(panel);
        }
        this.container.appendChild(fragment);
        this.refresh();
    }

    read() {
        if (!this.rows.length) return null;
        const result = [];
        for (const { img_id, filename, fields } of this.rows) {
            const values = [];
            const labels = [];
            const sources = [];
            for (const input of fields.querySelectorAll('input:enabled')) {
                if (!input.value.trim()) {
                    input.focus();
                    return null;
                }
                values.push(input.value);
                labels.push(input.dataset.field);
                sources.push(input.dataset.source === undefined ? null : Number(input.dataset.source));
            }
            result.push({ img_id, filename, values, fields: labels, source_columns: sources });
        }
        return result;
    }
}
