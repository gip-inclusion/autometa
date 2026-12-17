// Exemple à adapter : des visites par mois et par appareil, une ligne par couple dans `data.rows`.
// Les composants viennent de `components.js`.

async function loadData() {
    const response = await fetch('data.json');
    if (!response.ok) throw new Error(`data.json : HTTP ${response.status}`);
    return response.json();
}

function build(rawRows, lastMonth) {
    const rows = rawRows.map(row => ({ ...row, device: String(row.device ?? '') || 'Non renseigné' }));
    const presentMonths = new Set(rows.map(row => row.month));
    // Why: le dernier mois attendu vient du cron ; déduit des lignes, une panne récente passerait inaperçue.
    const months = monthsBetween([...presentMonths].sort()[0], lastMonth);
    const devices = topAndOthers(
        [...new Set(rows.map(row => row.device))].map(device => ({
            device,
            visits: sum(rows.filter(row => row.device === device), 'visits'),
        })),
        'visits',
        'device',
        8,
    ).map(item => item.device);
    const grouped = rows.map(row => ({ ...row, group: devices.includes(row.device) ? row.device : 'Autres' }));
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
    // Une catégorie absente d'un mois mesuré vaut zéro, une valeur `null` reste manquante.
    const total = (selection, period) => {
        const measured = selection.filter(row => period.includes(row.month));
        const complete = period.every(month => presentMonths.has(month)) && !measured.some(row => isMissing(row.visits));
        return complete ? (sum(measured, 'visits') ?? 0) : null;
    };

    function render({ period, device }) {
        const count = Math.min(period, months.length);
        const current = months.slice(-count);
        const before = months.slice(0, -count).slice(-count);
        const last = months.at(-1);
        const sameMonthLastYear = months.at(-13);
        const selection = grouped.filter(row => !device || row.group === device);
        const visible = selection.filter(row => current.includes(row.month));
        const visits = sum(visible, 'visits');
        const measured = current.filter(month => presentMonths.has(month)).length;
        // Why: un total sur 8 mois mesurés ne se lit pas comme un total sur 12.
        const span = measured === count ? `${count} mois` : `${measured} mois mesurés sur ${count}`;

        showResults(visits !== null);
        if (visits === null) return;

        renderKpis(document.getElementById('kpis'), [
            {
                label: `Visites sur ${span}`,
                value: visits,
                previous: before.length === count && total(selection, current) !== null ? total(selection, before) : null,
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

        const shown = devices.filter(name => visible.some(row => row.group === name));
        const byDevice = name => visible.filter(row => row.group === name);
        updateChart(
            evolution,
            current.map(formatMonth),
            shown.map(name => ({
                label: name,
                ...styles.get(name),
                data: current.map(month => total(byDevice(name), [month])),
            })),
        );
        const ranked = topAndOthers(
            shown.map(name => ({ device: name, visits: sum(byDevice(name), 'visits') })),
            'visits',
            'device',
        );
        document.getElementById('breakdown-title').textContent = `Visites par appareil sur ${span}`;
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

function showResults(shown) {
    document.getElementById('empty').hidden = shown;
    document.getElementById('results').hidden = !shown;
}

async function init() {
    const data = await loadData();
    // Why: sans dernier mois attendu, aucune période ne se construit : la page dirait à tort « Aucune donnée ».
    if (data.rows?.length && !data.metadata?.last_month) throw new Error('data.json : metadata.last_month manquant');
    document.getElementById('generated-at').textContent = data.metadata?.generated_at ?? 'date inconnue';
    if (data.rows?.length) build(data.rows, data.metadata.last_month);
    else showResults(false);
}

init().catch(error => {
    console.error(error);
    document.getElementById('results').hidden = true;
    const block = document.getElementById('error');
    block.textContent = 'Les données n’ont pas pu être affichées. Rechargez la page, ou réessayez plus tard.';
    block.hidden = false;
});
