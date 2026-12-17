/* AboveDeck sunrise cloud field for the map overlay. */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.AboveDeckClouds = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  const BOUNDS = { west: -125.45, south: 42.0, east: -116.25, north: 49.15 };
  const STEP = 0.7;
  const SUNRISE_HOUR_UTC = 15;
  const IMAGE_WIDTH = 420;
  const IMAGE_HEIGHT = 330;

  function axes(min, max, step) {
    const values = [];
    for (let value = min; value <= max + 1e-6; value += step) {
      values.push(Math.round(value * 100) / 100);
    }
    return values;
  }

  function gridPoints() {
    const lats = axes(BOUNDS.south, BOUNDS.north, STEP);
    const lons = axes(BOUNDS.west, BOUNDS.east, STEP);
    const points = [];
    lats.forEach((lat) => {
      lons.forEach((lon) => points.push({ lat, lon }));
    });
    return { lats, lons, points };
  }

  function pickSunriseIndex(times) {
    if (!times || !times.length) return 0;
    let best = 0;
    let bestDistance = 48;
    times.forEach((stamp, index) => {
      const hour = Number(String(stamp).slice(11, 13));
      if (Number.isNaN(hour)) return;
      const distance = Math.abs(hour - SUNRISE_HOUR_UTC);
      if (distance < bestDistance) {
        best = index;
        bestDistance = distance;
      }
    });
    return best;
  }

  function cloudAlpha(low, total) {
    const lowFraction = low == null || Number.isNaN(low) ? null : Math.min(1, Math.max(0, low / 100));
    const totalFraction = total == null || Number.isNaN(total) ? lowFraction : Math.min(1, Math.max(0, total / 100));
    if (lowFraction == null && totalFraction == null) return 0;
    const deck = lowFraction == null || lowFraction < 0.3
      ? 0
      : Math.pow((lowFraction - 0.3) / 0.7, 0.9) * 0.8;
    const veil = totalFraction == null ? 0 : totalFraction * 0.14;
    return Math.min(0.8, Math.max(deck, veil));
  }

  function fieldFromRows(rows) {
    const grid = gridPoints();
    if (!rows || rows.length !== grid.points.length) {
      throw new Error('cloud forecast did not match the map grid');
    }
    const low = new Float32Array(grid.points.length);
    const total = new Float32Array(grid.points.length);
    rows.forEach((row, index) => {
      const hourly = (row && row.hourly) || {};
      const hour = pickSunriseIndex(hourly.time);
      const lowValue = hourly.cloud_cover_low ? hourly.cloud_cover_low[hour] : null;
      const totalValue = hourly.cloud_cover ? hourly.cloud_cover[hour] : null;
      low[index] = lowValue == null ? NaN : lowValue;
      total[index] = totalValue == null ? NaN : totalValue;
    });
    return { lats: grid.lats, lons: grid.lons, low, total };
  }

  function sample(values, lons, lats, lon, lat) {
    const x = (lon - lons[0]) / (lons[1] - lons[0]);
    const y = (lat - lats[0]) / (lats[1] - lats[0]);
    const x0 = Math.max(0, Math.min(lons.length - 1, Math.floor(x)));
    const y0 = Math.max(0, Math.min(lats.length - 1, Math.floor(y)));
    const x1 = Math.min(lons.length - 1, x0 + 1);
    const y1 = Math.min(lats.length - 1, y0 + 1);
    const tx = x1 === x0 ? 0 : Math.max(0, Math.min(1, x - x0));
    const ty = y1 === y0 ? 0 : Math.max(0, Math.min(1, y - y0));
    const at = (yi, xi) => values[yi * lons.length + xi];
    const v00 = at(y0, x0);
    const v10 = at(y0, x1);
    const v01 = at(y1, x0);
    const v11 = at(y1, x1);
    const known = [v00, v10, v01, v11].filter((value) => !Number.isNaN(value));
    if (!known.length) return null;
    const fill = known.reduce((sum, value) => sum + value, 0) / known.length;
    const a = Number.isNaN(v00) ? fill : v00;
    const b = Number.isNaN(v10) ? fill : v10;
    const c = Number.isNaN(v01) ? fill : v01;
    const d = Number.isNaN(v11) ? fill : v11;
    return a * (1 - tx) * (1 - ty) + b * tx * (1 - ty) + c * (1 - tx) * ty + d * tx * ty;
  }

  function boxBlur(source, width, height, radius) {
    const next = new Float32Array(source.length);
    const horizontal = new Float32Array(source.length);
    const span = radius * 2 + 1;
    for (let y = 0; y < height; y += 1) {
      let sum = 0;
      for (let x = -radius; x <= radius; x += 1) {
        sum += source[y * width + Math.max(0, Math.min(width - 1, x))];
      }
      for (let x = 0; x < width; x += 1) {
        horizontal[y * width + x] = sum / span;
        const leave = x - radius;
        const enter = x + radius + 1;
        sum -= source[y * width + Math.max(0, Math.min(width - 1, leave))];
        sum += source[y * width + Math.max(0, Math.min(width - 1, enter))];
      }
    }
    for (let x = 0; x < width; x += 1) {
      let sum = 0;
      for (let y = -radius; y <= radius; y += 1) {
        sum += horizontal[Math.max(0, Math.min(height - 1, y)) * width + x];
      }
      for (let y = 0; y < height; y += 1) {
        next[y * width + x] = sum / span;
        const leave = y - radius;
        const enter = y + radius + 1;
        sum -= horizontal[Math.max(0, Math.min(height - 1, leave)) * width + x];
        sum += horizontal[Math.max(0, Math.min(height - 1, enter)) * width + x];
      }
    }
    return next;
  }

  function paintField(field, width, height) {
    width = width || IMAGE_WIDTH;
    height = height || IMAGE_HEIGHT;
    const deck = new Float32Array(width * height);
    const veil = new Float32Array(width * height);
    const lonSpan = field.lons[field.lons.length - 1] - field.lons[0];
    const latSpan = field.lats[field.lats.length - 1] - field.lats[0];
    for (let y = 0; y < height; y += 1) {
      const lat = field.lats[field.lats.length - 1] - (y / (height - 1)) * latSpan;
      for (let x = 0; x < width; x += 1) {
        const lon = field.lons[0] + (x / (width - 1)) * lonSpan;
        const low = sample(field.low, field.lons, field.lats, lon, lat);
        const total = sample(field.total, field.lons, field.lats, lon, lat);
        const index = y * width + x;
        const lowFraction = low == null || Number.isNaN(low) ? 0 : Math.min(1, Math.max(0, low / 100));
        const totalFraction = total == null || Number.isNaN(total) ? lowFraction : Math.min(1, Math.max(0, total / 100));
        deck[index] = lowFraction < 0.3 ? 0 : Math.pow((lowFraction - 0.3) / 0.7, 0.9);
        veil[index] = totalFraction;
      }
    }
    const softDeck = boxBlur(boxBlur(deck, width, height, 6), width, height, 3);
    const softVeil = boxBlur(boxBlur(veil, width, height, 6), width, height, 3);
    const pixels = new Uint8ClampedArray(width * height * 4);
    for (let i = 0; i < softDeck.length; i += 1) {
      const lowFraction = Math.max(0, Math.min(1, softDeck[i]));
      const totalFraction = Math.max(0, Math.min(1, softVeil[i]));
      const cover = cloudAlpha(lowFraction * 100, totalFraction * 100);
      const offset = i * 4;
      pixels[offset] = Math.round(214 - lowFraction * 78);
      pixels[offset + 1] = Math.round(222 - lowFraction * 62);
      pixels[offset + 2] = Math.round(232 - lowFraction * 42);
      pixels[offset + 3] = Math.round(cover * 255);
    }
    return { width, height, pixels };
  }

  function paintOnto(canvas, field) {
    const image = paintField(field);
    canvas.width = image.width;
    canvas.height = image.height;
    const context = canvas.getContext('2d');
    const data = new ImageData(image.pixels, image.width, image.height);
    context.putImageData(data, 0, 0);
    return canvas.toDataURL('image/png');
  }

  function imageCoordinates() {
    const grid = gridPoints();
    const west = grid.lons[0];
    const east = grid.lons[grid.lons.length - 1];
    const south = grid.lats[0];
    const north = grid.lats[grid.lats.length - 1];
    return [
      [west, north],
      [east, north],
      [east, south],
      [west, south],
    ];
  }

  return {
    BOUNDS,
    SUNRISE_HOUR_UTC,
    gridPoints,
    pickSunriseIndex,
    cloudAlpha,
    fieldFromRows,
    sample,
    paintField,
    paintOnto,
    imageCoordinates,
  };
});
