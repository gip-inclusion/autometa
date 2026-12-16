// Exemple à adapter : des visites par mois et par appareil, une ligne par couple dans `data.rows`.
// Les composants viennent de `components.js`.

async function loadData() {
    const response = await fetch('data.json');
    if (!response.ok) throw new Error(`data.json : HTTP ${response.status}`);
    return response.json();
}

function build(rows) {
    const presentMonths = new Set(rows.map(row => row.month));
    const sortedMonths = [...presentMonths].sort();
    const months = monthsBetween(sortedMonths[0], sortedMonths.at(-1));
    const devices = topAndOthers(
        [...new Set(rows.map(row => row.device))].map(device => ({
            device,
            visits: sum(rows.filter(row => row.device === device), 'visits'),
        })),
        'visits',
        'device',
        8,
    ).map(item => item.device);
    const grouped = rows.map(row => (devices.includes(row.device) ? row : { ...row, device: 'Autres' }));
    const styles = seriesStyles(devices);

    const evolution = createChart(document.getElementById('evolution'), { type: 'line', unit: 'visites', legend: true });
    const breakdown = createChart(document.getElementById('breakdown'), {
        type: 'bar',
        unit: 'visites',
        horizontal: true,
    });
    const updateTable = createTable(document.getElementById('details'), {
        caption: 'Visites par mois et par appareil',
        columns: [
            { key: 'month', label: 'Mois', format: formatMonth },
            { key: 'device', label: 'Appareil' },
            { key: 'visits', label: 'Visites', format: formatNumber, numeric: true },
        ],
        sort: { key: 'month', descending: true },
    });

    // Why: une période où il manque un mois ne se compare pas à une période complète.
    const isComplete = period => period.every(month => presentMonths.has(month));
    const total = (selection, period) =>
        isComplete(period)
            ? (sum(selection.filter(row => period.includes(row.month)), 'visits') ?? 0)
            : null;

    function render({ period, device }) {
        const count = Math.min(Number(period), months.length);
        const current = months.slice(-count);
        const before = months.slice(0, -count).slice(-count);
        const last = months.at(-1);
        const sameMonthLastYear = months.at(-13);
        const selection = grouped.filter(row => !device || row.device === device);
        const visible = selection.filter(row => current.includes(row.month));

        document.getElementById('empty').hidden = visible.length > 0;
        document.getElementById('results').hidden = visible.length === 0;
        if (!visible.length) return;

        renderKpis(document.getElementById('kpis'), [
            {
                label: `Visites sur ${count} mois`,
                value: sum(visible, 'visits'),
                previous: before.length === count && isComplete(current) ? total(selection, before) : null,
                comparison: `vs les ${count} mois précédents`,
                better: 'up',
            },
            {
                label: `Visites en ${formatMonth(last)}`,
                value: total(selection, [last]),
                previous: sameMonthLastYear ? total(selection, [sameMonthLastYear]) : null,
                comparison: 'vs le même mois un an avant',
                better: 'up',
            },
        ]);

        const shown = devices.filter(name => visible.some(row => row.device === name));
        const byDevice = name => visible.filter(row => row.device === name);
        updateChart(
            evolution,
            current.map(formatMonth),
            shown.map(name => ({
                label: name,
                ...styles.get(name),
                // Why: un mois sans aucune ligne est une panne de collecte, la courbe s'interrompt ; un appareil
                // absent d'un mois mesuré vaut bien zéro.
                data: current.map(month =>
                    presentMonths.has(month) ? (sum(byDevice(name).filter(row => row.month === month), 'visits') ?? 0) : null,
                ),
            })),
        );
        const ranked = topAndOthers(
            shown.map(name => ({ device: name, visits: sum(byDevice(name), 'visits') })),
            'visits',
            'device',
        );
        updateChart(
            breakdown,
            ranked.map(item => item.device),
            [{ label: 'Visites', data: ranked.map(item => item.visits), color: cssColor('series-1') }],
        );
        updateTable(visible);
    }

    mountFilters(
        document.getElementById('filters'),
        [
            {
                key: 'period',
                label: 'Période',
                options: [12, 6, 3].map(n => ({ value: n, label: `${n} derniers mois` })),
            },
            {
                key: 'device',
                label: 'Appareil',
                options: [{ value: '', label: 'Tous' }, ...devices.map(name => ({ value: name, label: name }))],
            },
        ],
        render,
    );
}

async function init() {
    const data = await loadData();
    document.getElementById('generated-at').textContent = data.metadata?.generated_at ?? 'date inconnue';
    if (data.rows?.length) build(data.rows);
    else document.getElementById('empty').hidden = false;
}

init().catch(error => {
    console.error(error);
    document.getElementById('results').hidden = true;
    const block = document.getElementById('error');
    block.textContent = 'Les données n’ont pas pu être affichées. Rechargez la page, ou réessayez plus tard.';
    block.hidden = false;
});
