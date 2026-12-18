const assert = require('assert');
const rank = require('./rank-peaks');

// Gazetteer coordinates. Elevations are realistic stand-ins so the ranking
// contract is explicit: Rainier's summit cluster collapses, Vesper and Del
// Campo both stay, and a taller distant volcano is not buried under Rainier.
const peaks = [
  { id: 1, name: 'Mount Rainier', lat: 46.8528267, lon: -121.7604408, elevation_m: 4392, above_cloud_prob: 0.92 },
  { id: 2, name: 'Crater Peak', lat: 46.8528267, lon: -121.7604408, elevation_m: 4320, above_cloud_prob: 0.92 },
  { id: 3, name: 'Point Success', lat: 46.8458108, lon: -121.7672066, elevation_m: 4315, above_cloud_prob: 0.93 },
  { id: 4, name: 'Liberty Cap', lat: 46.8629752, lon: -121.7748468, elevation_m: 4303, above_cloud_prob: 0.93 },
  { id: 5, name: 'Gibraltar Rock', lat: 46.8458, lon: -121.7454, elevation_m: 3650, above_cloud_prob: 0.91 },
  { id: 6, name: 'Little Tahoma Peak', lat: 46.8494225, lon: -121.7113905, elevation_m: 3395, above_cloud_prob: 0.86 },
  { id: 7, name: 'Mount Hood', lat: 45.3736, lon: -121.6959, elevation_m: 3426, above_cloud_prob: 0.9 },
  { id: 8, name: 'Del Campo Peak', lat: 47.9908622, lon: -121.4703745, elevation_m: 2015, above_cloud_prob: 0.83 },
  { id: 9, name: 'Vesper Peak', lat: 48.0128351, lon: -121.5178588, elevation_m: 1894, above_cloud_prob: 0.84 },
  { id: 10, name: 'Sperry Peak', lat: 48.0159, lon: -121.5025, elevation_m: 1865, above_cloud_prob: 0.82 },
];

const rainierSummits = ['Mount Rainier', 'Crater Peak', 'Point Success', 'Liberty Cap', 'Gibraltar Rock'];

const byArea = rank.sortPeaks(peaks, 'area');
const areaNames = byArea.map((peak) => peak.name);

assert.deepStrictEqual(areaNames.slice(0, 2), ['Mount Rainier', 'Mount Hood']);
assert.ok(areaNames.includes('Vesper Peak'), 'Vesper stays visible');
assert.ok(areaNames.includes('Del Campo Peak'), 'Del Campo stays visible next to Vesper');
assert.ok(areaNames.includes('Little Tahoma Peak'), 'a distinct nearby Rainier peak can still show');
rainierSummits.slice(1).forEach((name) => {
  assert.ok(!areaNames.includes(name), `${name} should fold into Mount Rainier`);
});
assert.ok(!areaNames.includes('Sperry Peak'), 'Sperry is too close to Vesper to take its own row');

const rainier = byArea.find((peak) => peak.name === 'Mount Rainier');
assert.strictEqual(rainier.nearbyCount, 4);
assert.ok(rainier.nearbyNames.includes('Point Success'));
assert.ok(rainier.nearbyNames.includes('Liberty Cap'));

const vesper = byArea.find((peak) => peak.name === 'Vesper Peak');
const delCampo = byArea.find((peak) => peak.name === 'Del Campo Peak');
assert.ok(vesper.nearbyNames.includes('Sperry Peak') || delCampo.nearbyNames.includes('Sperry Peak'));
assert.ok(areaNames.indexOf('Del Campo Peak') < areaNames.indexOf('Vesper Peak'));

const byTallest = rank.sortPeaks(peaks, 'tallest');
assert.strictEqual(byTallest[0].name, 'Mount Rainier');
assert.ok(!byTallest.map((peak) => peak.name).includes('Liberty Cap'));
assert.ok(byTallest.map((peak) => peak.name).includes('Mount Hood'));
assert.ok(byTallest.map((peak) => peak.name).includes('Vesper Peak'));
assert.ok(byTallest.map((peak) => peak.name).includes('Del Campo Peak'));

const byChance = rank.sortPeaks(peaks, 'chance');
assert.strictEqual(byChance[0].name, 'Point Success');
assert.strictEqual(byChance[1].name, 'Liberty Cap');
rainierSummits.forEach((name) => {
  assert.ok(byChance.map((peak) => peak.name).includes(name));
});
assert.strictEqual(byChance[0].nearbyCount, 0);

// A short peak on a clearly better deck still outranks a tall peak under the clouds.
const deck = rank.sortPeaks([
  { id: 1, name: 'Mount Rainier', lat: 46.85, lon: -121.76, elevation_m: 4392, above_cloud_prob: 0.42 },
  { id: 2, name: 'Vesper Peak', lat: 48.01, lon: -121.52, elevation_m: 1894, above_cloud_prob: 0.91 },
], 'area');
assert.deepStrictEqual(deck.map((peak) => peak.name), ['Vesper Peak', 'Mount Rainier']);

assert.strictEqual(rank.sortPeaks([], 'area').length, 0);

// A higher-scoring satellite must not become the card for the massif.
// Crater Peak ties Rainier's elevation and yields to the Mount name.
const rainierCluster = [
  { id: 1, name: 'Crater Peak', lat: 46.8528215, lon: -121.7604465, elevation_m: 4391, above_cloud_prob: 0.42 },
  { id: 2, name: 'Mount Rainier', lat: 46.8528267, lon: -121.7604408, elevation_m: 4391, above_cloud_prob: 0.4 },
  { id: 3, name: 'Point Success', lat: 46.8458108, lon: -121.7672066, elevation_m: 4311, above_cloud_prob: 0.55 },
  { id: 4, name: 'Liberty Cap', lat: 46.8629752, lon: -121.7748468, elevation_m: 4303, above_cloud_prob: 0.58 },
  { id: 5, name: 'Saint Andrews Rock', lat: 46.8534354, lon: -121.7892501, elevation_m: 3531, above_cloud_prob: 0.64 },
  { id: 6, name: 'Little Tahoma Peak', lat: 46.8494225, lon: -121.7113905, elevation_m: 3370, above_cloud_prob: 0.65 },
];
const cluster = rank.sortPeaks(rainierCluster, 'area');
const clusterNames = cluster.map((peak) => peak.name);
assert.deepStrictEqual(clusterNames, ['Little Tahoma Peak', 'Mount Rainier']);
const rainierCard = cluster.find((peak) => peak.name === 'Mount Rainier');
['Crater Peak', 'Point Success', 'Liberty Cap', 'Saint Andrews Rock'].forEach((name) => {
  assert.ok(rainierCard.nearbyNames.includes(name), `${name} grouped under Mount Rainier`);
});

// Two strong short peaks nearby must not crowd out the tall mountain.
const crowded = rank.sortPeaks([
  { id: 1, name: 'Foothill', lat: 46.9, lon: -121.76, elevation_m: 1800, above_cloud_prob: 0.95 },
  { id: 2, name: 'Knob', lat: 46.88, lon: -121.7, elevation_m: 1900, above_cloud_prob: 0.93 },
  { id: 3, name: 'Mount Rainier', lat: 46.8528, lon: -121.7604, elevation_m: 4391, above_cloud_prob: 0.42 },
], 'area');
assert.deepStrictEqual(crowded.map((peak) => peak.name).sort(), ['Knob', 'Mount Rainier']);

// Observation Rock is within 8 km of Rainier but not of Little Tahoma.
// It must not open a third card on the far side of the mountain.
const farSide = rank.sortPeaks([
  { id: 1, name: 'Little Tahoma Peak', lat: 46.8494225, lon: -121.7113905, elevation_m: 3370, above_cloud_prob: 0.65 },
  { id: 2, name: 'Mount Rainier', lat: 46.8528267, lon: -121.7604408, elevation_m: 4391, above_cloud_prob: 0.3 },
  { id: 3, name: 'Observation Rock', lat: 46.9016, lon: -121.8068, elevation_m: 2543, above_cloud_prob: 0.39 },
  { id: 4, name: 'Mount Ruth', lat: 46.8764904, lon: -121.7160758, elevation_m: 2646, above_cloud_prob: 0 },
], 'area');
assert.deepStrictEqual(farSide.map((peak) => peak.name).sort(), ['Little Tahoma Peak', 'Mount Rainier']);

console.log('rank-peaks tests passed');
