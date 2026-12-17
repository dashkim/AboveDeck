const assert = require('assert');
const clouds = require('./cloud-overlay.js');

const grid = clouds.gridPoints();
assert.ok(grid.lons.length >= 8 && grid.lats.length >= 8);
assert.strictEqual(grid.points.length, grid.lons.length * grid.lats.length);
assert.ok(grid.lons[0] < -124 && grid.lons[grid.lons.length - 1] > -117);
assert.ok(grid.lats[0] < 43 && grid.lats[grid.lats.length - 1] > 48);

const times = ['2026-12-18T12:00', '2026-12-18T15:00', '2026-12-18T18:00'];
assert.strictEqual(clouds.pickSunriseIndex(times), 1);
assert.strictEqual(clouds.pickSunriseIndex(['2026-12-18T14:00', '2026-12-18T16:00']), 0);

assert.ok(clouds.cloudAlpha(100, 100) > clouds.cloudAlpha(0, 40));
assert.ok(clouds.cloudAlpha(0, 40) > clouds.cloudAlpha(0, 0));
assert.strictEqual(clouds.cloudAlpha(null, null), 0);

const rows = grid.points.map((point) => ({
  hourly: {
    time: ['2026-12-18T15:00'],
    cloud_cover_low: [point.lon < -121 ? 90 : 10],
    cloud_cover: [point.lon < -121 ? 95 : 20],
  },
}));
const field = clouds.fieldFromRows(rows);
const west = clouds.sample(field.low, field.lons, field.lats, grid.lons[0], grid.lats[2]);
const east = clouds.sample(field.low, field.lons, field.lats, grid.lons[grid.lons.length - 1], grid.lats[2]);
assert.ok(west > 80, `west low cloud should be the deck, got ${west}`);
assert.ok(east < 20, `east low cloud should stay thin, got ${east}`);

const midLon = (grid.lons[0] + grid.lons[1]) / 2;
const mid = clouds.sample(field.low, field.lons, field.lats, midLon, grid.lats[0]);
assert.ok(Math.abs(mid - 90) < 1, `cell midpoint stays on the west deck, got ${mid}`);

const image = clouds.paintField(field, 80, 60);
assert.strictEqual(image.pixels.length, 80 * 60 * 4);
const westAlpha = image.pixels[30 * 80 * 4 + 4 + 3];
const eastAlpha = image.pixels[30 * 80 * 4 + 76 * 4 + 3];
assert.ok(westAlpha > eastAlpha, `cloud overlay should be thicker in the west (${westAlpha} vs ${eastAlpha})`);

const corners = clouds.imageCoordinates();
assert.deepStrictEqual(corners[0], [grid.lons[0], grid.lats[grid.lats.length - 1]]);
assert.deepStrictEqual(corners[2], [grid.lons[grid.lons.length - 1], grid.lats[0]]);

console.log('cloud-overlay tests passed');
