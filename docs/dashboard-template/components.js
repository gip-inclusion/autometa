// Composants du gabarit : filtres, chiffres clés, graphiques, tableau triable. Un point de départ :
// les reprendre, les adapter ou s'en passer selon la question posée. Tout texte passe par `textContent` : une donnée externe n'est jamais lue comme du HTML.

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

/** Trie par valeur décroissante, « Autres » en dernier, et y regroupe la fin, pour des valeurs qui s'additionnent. */
function topAndOthers(items, value, label, max = 15) {
    const isOthers = item => item[label] === 'Autres';
    const sorted = items.toSorted((a, b) => isOthers(a) - isOthers(b) || b[value] - a[value]);
    if (sorted.length <= max) return sorted;
    // Why: les données peuvent déjà contenir une catégorie « Autres », à fondre dans le regroupement.
    const kept = sorted.filter(item => !isOthers(item)).slice(0, max - 1);
    const others = sum(sorted.filter(item => !kept.includes(item)), value);
    return [...kept, { [label]: 'Autres', [value]: others }];
}

/** Coupe un nom long en lignes de 24 caractères au plus, entre les mots si possible. */
function wrapLabel(label) {
    return (String(label).match(/.{1,24}(?:\s|$)|\S{24}/g) ?? ['']).map(line => line.trim());
}

/** Réduit un nom à 40 caractères par le milieu : deux noms au même début ou à la même fin restent distincts. */
function shortenLabel(label) {
    const text = String(label);
    return text.length > 40 ? `${text.slice(0, 20)}…${text.slice(-19)}` : text;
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
        onChange(Object.fromEntries(filters.map(({ key, options }, i) => [key, options[selects[i].selectedIndex].value])));
    };
    container.append(summary);
    container.addEventListener('change', apply);
    apply();
}

/**
 * Chiffres clés : [{ label, value, previous, comparison, better, format, count }]. `comparison` nomme la référence
 * (« vs les 6 mois précédents ») ; `better` dit quel sens est bon : 'up', 'down', ou rien si aucun ne l'est.
 * `count` est l'effectif sur lequel un taux est calculé : il s'affiche, et `verify_dashboard` le contrôle.
 * L'évolution d'un taux (`format: formatPercent`) s'écrit en points : de 50 % à 40 %, « -10 points ».
 */
function renderKpis(container, kpis) {
    container.replaceChildren(
        ...kpis.map(({ label, value, previous, comparison, better, format = formatNumber, count }) => {
            const trend = element('p', { className: 'kpi-trend' });
            const rate = format === formatPercent;
            if (isMissing(value) || isMissing(previous) || (!rate && previous === 0)) {
                trend.textContent = `Pas de comparaison possible (${comparison})`;
            } else {
                const change = rate ? (value - previous) * 100 : (value - previous) / Math.abs(previous);
                const direction = change > 0 ? 'up' : 'down';
                if (better && change !== 0) trend.classList.add(direction === better ? 'good' : 'bad');
                const arrow = change === 0 ? '=' : change > 0 ? '▲ +' : '▼ ';
                const amount = rate
                    ? `${formatNumber(change)} ${Math.abs(change) < 2 ? 'point' : 'points'}`
                    : formatPercent(change);
                trend.textContent = `${arrow}${change === 0 ? '' : amount} ${comparison}`;
            }
            const figure = element('p', { className: 'kpi-value', textContent: format(value) });
            if (!isMissing(count)) figure.dataset.count = count;
            return element(
                'article',
                { className: 'kpi' },
                element('h2', { textContent: label }),
                figure,
                ...(isMissing(count) ? [] : [element('p', { className: 'kpi-trend', textContent: `Effectif : ${formatNumber(count)}` })]),
                trend,
            );
        }),
    );
}

/**
 * Graphique Chart.js aux réglages du gabarit. Le mettre à jour par `updateChart`, sans le recréer. `format` écrit les
 * valeurs de l'axe et de l'infobulle : `formatPercent` pour un taux, sans `unit`.
 */
function createChart(canvas, { type, unit = '', horizontal = false, legend = false, format = formatNumber }) {
    const narrow = window.matchMedia('(max-width: 600px)').matches;
    const valueAxis = { beginAtZero: true, grid: { color: cssColor('grid') }, ticks: { callback: value => format(value) } };
    const categoryAxis = { grid: { display: false } };
    if (horizontal) {
        categoryAxis.ticks = {
            autoSkip: false,
            callback(value) {
                return wrapLabel(this.getLabelForValue(value));
            },
        };
        const box = element('div', { className: 'chart-box' });
        canvas.replaceWith(box);
        box.append(canvas);
    }
    // Why: la légende ne passe pas à la ligne, un nom plus large que l'écran d'un téléphone y serait coupé.
    const generateLabels = chart =>
        Chart.defaults.plugins.legend.labels
            .generateLabels(chart)
            .map(item => ({ ...item, text: narrow ? shortenLabel(item.text) : item.text }));
    Chart.defaults.font.family = 'Marianne, system-ui, sans-serif';
    Chart.defaults.color = cssColor('text-muted');
    return new Chart(canvas, {
        type,
        data: { labels: [], datasets: [] },
        options: {
            animation: false,
            maintainAspectRatio: !horizontal,
            aspectRatio: narrow ? 1.2 : 2,
            indexAxis: horizontal ? 'y' : 'x',
            interaction: { mode: 'index', axis: horizontal ? 'y' : 'x', intersect: false },
            scales: horizontal ? { x: valueAxis, y: categoryAxis } : { x: categoryAxis, y: valueAxis },
            plugins: {
                legend: { display: legend, position: 'bottom', labels: { usePointStyle: true, generateLabels } },
                tooltip: {
                    callbacks: {
                        label({ dataset, dataIndex, raw }) {
                            const count = dataset.counts?.[dataIndex];
                            const base = isMissing(count) ? '' : ` (effectif : ${formatNumber(count)})`;
                            return `${dataset.label} : ${format(raw)} ${unit}`.trim() + base;
                        },
                    },
                },
            },
        },
    });
}

/** Remplace les données sans vider le graphique. `series` : [{ label, data, color, shape, counts }], `counts` pour l'effectif de chaque taux. */
function updateChart(chart, labels, series) {
    const isLine = chart.config.type === 'line';
    if (chart.options.indexAxis === 'y') {
        const lines = Math.max(1, ...labels.map(label => wrapLabel(label).length));
        const bandHeight = Math.max(lines * 15, series.length * 12) + 14;
        chart.canvas.parentElement.style.height = `${labels.length * bandHeight + 50}px`;
        chart.resize();
    }
    chart.data.labels = labels;
    chart.data.datasets = series.map(({ label, data, color, shape, counts }) => ({
        label,
        data,
        counts,
        backgroundColor: color,
        borderColor: color,
        borderWidth: isLine ? 2 : 0,
        // Why: sans contour, les formes en traits (étoile, croix) disparaissent de la légende des barres.
        pointStyle: isLine ? shape : 'rect',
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
    let printing = false;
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
        const sorted = rows.toSorted(compare);
        const visible = printing ? sorted : sorted.slice(page * pageSize, (page + 1) * pageSize);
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
        pager.hidden = printing || pages === 1;
    }

    const table = element(
        'table',
        {},
        element('caption', { textContent: caption }),
        element('thead', {}, element('tr', {}, ...headers)),
        body,
    );
    container.replaceChildren(element('div', { className: 'table-scroll' }, table), pager);

    // Why: sur papier, la pagination ferait disparaître les lignes des autres pages.
    for (const [event, isPrinting] of [['beforeprint', true], ['afterprint', false]]) {
        window.addEventListener(event, () => {
            printing = isPrinting;
            draw();
        });
    }

    return newRows => {
        rows = newRows;
        page = 0;
        draw();
    };
}
