// Composants du gabarit : filtres, chiffres clés, graphiques, tableau triable. À utiliser depuis `app.js`,
// sans les réécrire. Tout texte passe par `textContent` : une donnée externe n'est jamais lue comme du HTML.

const numberFormat = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 1 });
const percentFormat = new Intl.NumberFormat('fr-FR', { style: 'percent', maximumFractionDigits: 1 });
const monthFormat = new Intl.DateTimeFormat('fr-FR', { month: 'short', year: 'numeric', timeZone: 'UTC' });

const isMissing = value => value === null || value === undefined || Number.isNaN(value);
const formatNumber = value => (isMissing(value) ? '–' : numberFormat.format(value));
const formatPercent = value => (isMissing(value) ? '–' : percentFormat.format(value));
const formatMonth = month => monthFormat.format(new Date(`${month}-01T00:00:00Z`));
const cssColor = name => getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();

function element(tag, properties = {}, ...children) {
    const node = Object.assign(document.createElement(tag), properties);
    node.append(...children);
    return node;
}

/** Total de `value`, ou `null` sans aucune ligne : une absence de donnée n'est pas un zéro. */
function sum(rows, value) {
    const known = rows.map(row => row[value]).filter(v => !isMissing(v));
    return known.length ? known.reduce((total, v) => total + v, 0) : null;
}

/** Tous les mois `YYYY-MM` de `first` à `last`, y compris ceux que les données ne contiennent pas. */
function monthsBetween(first, last) {
    const months = [];
    const cursor = new Date(`${first}-01T00:00:00Z`);
    while (cursor.toISOString().slice(0, 7) <= last) {
        months.push(cursor.toISOString().slice(0, 7));
        cursor.setUTCMonth(cursor.getUTCMonth() + 1);
    }
    return months;
}

/** Une couleur et une forme de point par entité, fixées une fois sur la liste complète, jamais sur la liste filtrée. */
function seriesStyles(entities) {
    const shapes = ['circle', 'rect', 'triangle', 'rectRot', 'star', 'cross', 'rectRounded', 'crossRot'];
    if (entities.length > shapes.length) {
        throw new Error(`${entities.length} séries pour ${shapes.length} couleurs : regrouper avec topAndOthers`);
    }
    return new Map(entities.map((entity, i) => [entity, { color: cssColor(`series-${i + 1}`), shape: shapes[i] }]));
}

/** Trie par valeur décroissante et regroupe la fin sous « Autres », pour des valeurs qui s'additionnent. */
function topAndOthers(items, value, label, max = 15) {
    const sorted = items.toSorted((a, b) => b[value] - a[value]);
    if (sorted.length <= max) return sorted;
    const others = sum(sorted.slice(max - 1), value);
    return [...sorted.slice(0, max - 1), { [label]: 'Autres', [value]: others }];
}

/**
 * Filtres sur une ligne, période en premier. `filters` : [{ key, label, options: [{ value, label }] }], première
 * option par défaut. Appelle `onChange({ key: valeur })` au départ puis à chaque choix : tout redessiner à partir de là.
 */
function mountFilters(container, filters, onChange) {
    // Why: les listes déroulantes disparaissent à l'impression, remplacées par les choix écrits en texte.
    const summary = element('p', { className: 'filters-summary' });
    const selects = filters.map(({ key, label, options }) => {
        const select = element('select', { id: `filter-${key}` });
        select.append(...options.map(option => new Option(option.label, option.value)));
        container.append(element('label', { htmlFor: select.id }, label, select));
        return select;
    });
    const apply = () => {
        summary.textContent = filters
            .map(({ label }, i) => `${label} : ${selects[i].selectedOptions[0].textContent}`)
            .join(' · ');
        onChange(Object.fromEntries(filters.map(({ key }, i) => [key, selects[i].value])));
    };
    container.append(summary);
    container.addEventListener('change', apply);
    apply();
}

/**
 * Chiffres clés : [{ label, value, previous, comparison, better, format }]. `comparison` nomme la référence
 * (« vs les 6 mois précédents ») ; `better` dit quel sens est bon : 'up', 'down', ou rien si aucun ne l'est.
 */
function renderKpis(container, kpis) {
    container.replaceChildren(
        ...kpis.map(({ label, value, previous, comparison, better, format = formatNumber }) => {
            const trend = element('p', { className: 'kpi-trend' });
            if (isMissing(value) || isMissing(previous) || previous === 0) {
                trend.textContent = `Pas de comparaison possible (${comparison})`;
            } else {
                const change = (value - previous) / previous;
                const direction = change > 0 ? 'up' : 'down';
                if (better && change !== 0) trend.classList.add(direction === better ? 'good' : 'bad');
                const arrow = change === 0 ? '=' : change > 0 ? '▲ +' : '▼ ';
                trend.textContent = `${arrow}${change === 0 ? '' : formatPercent(change)} ${comparison}`;
            }
            return element(
                'article',
                { className: 'kpi' },
                element('h2', { textContent: label }),
                element('p', { className: 'kpi-value', textContent: format(value) }),
                trend,
            );
        }),
    );
}

/** Graphique Chart.js aux réglages du gabarit. Le mettre à jour par `updateChart`, sans le recréer. */
function createChart(canvas, { type, unit, horizontal = false, legend = false }) {
    const narrow = window.matchMedia('(max-width: 600px)').matches;
    const valueAxis = { beginAtZero: true, grid: { color: cssColor('grid') }, ticks: { callback: formatNumber } };
    const categoryAxis = { grid: { display: false } };
    Chart.defaults.font.family = 'Marianne, system-ui, sans-serif';
    Chart.defaults.color = cssColor('text-muted');
    return new Chart(canvas, {
        type,
        data: { labels: [], datasets: [] },
        options: {
            animation: false,
            aspectRatio: narrow ? 1.2 : 2,
            indexAxis: horizontal ? 'y' : 'x',
            interaction: { mode: 'index', axis: horizontal ? 'y' : 'x', intersect: false },
            scales: horizontal ? { x: valueAxis, y: categoryAxis } : { x: categoryAxis, y: valueAxis },
            plugins: {
                legend: { display: legend, position: 'bottom', labels: { usePointStyle: true } },
                tooltip: {
                    callbacks: {
                        label: ({ dataset, raw }) => `${dataset.label} : ${formatNumber(raw)} ${unit}`,
                    },
                },
            },
        },
    });
}

/** Remplace les données sans vider le graphique. `series` : [{ label, data, color, shape }]. */
function updateChart(chart, labels, series) {
    chart.data.labels = labels;
    chart.data.datasets = series.map(({ label, data, color, shape }) => ({
        label,
        data,
        backgroundColor: color,
        borderColor: color,
        borderWidth: chart.config.type === 'line' ? 2 : 0,
        pointStyle: shape,
        pointRadius: 4,
        maxBarThickness: 28,
        spanGaps: false,
    }));
    chart.update();
}

/**
 * Tableau triable et paginé. `columns` : [{ key, label, format, numeric }]. Rend une fonction `update(rows)`
 * qui garde le tri choisi ; une valeur manquante reste en fin de tableau dans les deux sens.
 */
function createTable(container, { caption, columns, sort, pageSize = 25 }) {
    let rows = [];
    let page = 0;
    let { key: sortKey, descending = false } = sort;

    const body = element('tbody');
    const position = element('span');
    position.setAttribute('aria-live', 'polite');
    const turn = (label, step) => {
        const button = element('button', { type: 'button', className: 'secondary', textContent: label });
        button.addEventListener('click', () => {
            page += step;
            draw();
        });
        return button;
    };
    const previous = turn('Précédent', -1);
    const next = turn('Suivant', 1);
    const pager = element('div', { className: 'pager' }, previous, position, next);

    const headers = columns.map(({ key, label, numeric }) => {
        const button = element('button', { type: 'button', textContent: label });
        button.addEventListener('click', () => {
            descending = key === sortKey ? !descending : Boolean(numeric);
            sortKey = key;
            page = 0;
            draw();
        });
        return element('th', { scope: 'col', className: numeric ? 'numeric' : '' }, button);
    });

    function compare(a, b) {
        const [x, y] = [a[sortKey], b[sortKey]];
        if (isMissing(x) || isMissing(y)) return isMissing(x) - isMissing(y);
        const order = typeof x === 'number' ? x - y : String(x).localeCompare(String(y), 'fr', { numeric: true });
        return descending ? -order : order;
    }

    function draw() {
        const pages = Math.max(1, Math.ceil(rows.length / pageSize));
        const visible = rows.toSorted(compare).slice(page * pageSize, (page + 1) * pageSize);
        body.replaceChildren(
            ...visible.map(row =>
                element(
                    'tr',
                    {},
                    ...columns.map(({ key, format, numeric }) =>
                        element('td', {
                            className: numeric ? 'numeric' : '',
                            textContent: isMissing(row[key]) ? '–' : (format ?? String)(row[key]),
                        }),
                    ),
                ),
            ),
        );
        columns.forEach(({ key }, i) => {
            headers[i].ariaSort = key === sortKey ? (descending ? 'descending' : 'ascending') : 'none';
        });
        position.textContent = `Page ${page + 1} sur ${pages} (${formatNumber(rows.length)} lignes)`;
        previous.disabled = page === 0;
        next.disabled = page >= pages - 1;
        pager.hidden = pages === 1;
    }

    const table = element(
        'table',
        {},
        element('caption', { textContent: caption }),
        element('thead', {}, element('tr', {}, ...headers)),
        body,
    );
    container.replaceChildren(element('div', { className: 'table-scroll' }, table), pager);

    return newRows => {
        rows = newRows;
        page = 0;
        draw();
    };
}
