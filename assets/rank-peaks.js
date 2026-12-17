/*
 * Sidebar ranking.
 *
 * "By area" and "Tallest" keep one massif from filling the list. Summits within
 * 3 km fold into the tallest peak (so Rainier, not Saint Andrews Rock or Crater
 * Peak, represents that summit). A second peak up to 8 km away can still appear,
 * which is how Vesper and Del Campo both stay visible. Chance keeps every summit,
 * ordered only by above-cloud probability.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.AboveDeckRank = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  var MASSIF_KM = 3;
  var REGION_KM = 8;
  var MAX_PER_REGION = 2;
  var ELEVATION_TIE_M = 15;

  function haversineKm(a, b) {
    var earthKm = 6371;
    var toRad = function (deg) { return deg * Math.PI / 180; };
    var dLat = toRad(b.lat - a.lat);
    var dLon = toRad(b.lon - a.lon);
    var lat1 = toRad(a.lat);
    var lat2 = toRad(b.lat);
    var h = Math.sin(dLat / 2) * Math.sin(dLat / 2)
      + Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
    return 2 * earthKm * Math.asin(Math.min(1, Math.sqrt(h)));
  }

  function compareName(a, b) {
    return String(a.name || '').localeCompare(String(b.name || ''));
  }

  function byChance(a, b) {
    var prob = (Number(b.above_cloud_prob) || 0) - (Number(a.above_cloud_prob) || 0);
    if (prob) return prob;
    var elev = (Number(b.elevation_m) || 0) - (Number(a.elevation_m) || 0);
    if (elev) return elev;
    return compareName(a, b);
  }

  function byTallest(a, b) {
    var elev = (Number(b.elevation_m) || 0) - (Number(a.elevation_m) || 0);
    if (elev) return elev;
    var prob = (Number(b.above_cloud_prob) || 0) - (Number(a.above_cloud_prob) || 0);
    if (prob) return prob;
    return compareName(a, b);
  }

  // Same 10% inversion band: the taller mountain ranks first.
  // A clearly better deck (next band) still outranks a taller buried peak.
  function byArea(maxElev) {
    return function (a, b) {
      var bandA = Math.floor((Number(a.above_cloud_prob) || 0) * 10);
      var bandB = Math.floor((Number(b.above_cloud_prob) || 0) * 10);
      if (bandB !== bandA) return bandB - bandA;
      var elevA = maxElev > 0 ? (Number(a.elevation_m) || 0) / maxElev : 0;
      var elevB = maxElev > 0 ? (Number(b.elevation_m) || 0) / maxElev : 0;
      if (elevB !== elevA) return elevB - elevA;
      return byChance(a, b);
    };
  }

  function elevationOf(peak) {
    return Number(peak.elevation_m) || 0;
  }

  function isMountName(peak) {
    return /^Mount\b/i.test(peak.name || '');
  }

  // Tallest summit represents the massif. An equal-height alias such as
  // Crater Peak yields to "Mount Rainier".
  function byMassifRepresentative(a, b) {
    var elev = elevationOf(b) - elevationOf(a);
    if (Math.abs(elev) > ELEVATION_TIE_M) return elev;
    var mountA = isMountName(a) ? 1 : 0;
    var mountB = isMountName(b) ? 1 : 0;
    if (mountA !== mountB) return mountB - mountA;
    if (elev) return elev;
    return compareName(a, b);
  }

  function buildMassifs(peaks) {
    var massifs = [];
    peaks.slice().sort(byMassifRepresentative).forEach(function (peak) {
      var host = null;
      for (var i = 0; i < massifs.length; i += 1) {
        if (haversineKm(peak, massifs[i].rep) <= MASSIF_KM) {
          host = massifs[i];
          break;
        }
      }
      if (host) {
        host.members.push(peak.name);
        return;
      }
      massifs.push({ rep: peak, members: [] });
    });
    return massifs;
  }

  function namesOf(grouped, massif) {
    return [massif.rep.name].concat(grouped.get(massif.rep.id) || massif.members);
  }

  function attach(grouped, host, massif) {
    var names = grouped.get(host.rep.id) || host.members.slice();
    namesOf(grouped, massif).forEach(function (name) {
      if (name && name !== host.rep.name && names.indexOf(name) === -1) names.push(name);
    });
    grouped.set(host.rep.id, names);
    grouped.delete(massif.rep.id);
  }

  function diversify(peaks, compare) {
    var massifs = buildMassifs(peaks);
    massifs.sort(function (a, b) { return compare(a.rep, b.rep); });

    var featured = [];
    var grouped = new Map();

    massifs.forEach(function (massif) {
      var nearest = null;
      var nearestKm = Infinity;
      var neighbors = [];

      featured.forEach(function (kept) {
        var distance = haversineKm(massif.rep, kept.rep);
        if (distance < nearestKm) {
          nearestKm = distance;
          nearest = kept;
        }
        if (distance <= REGION_KM) neighbors.push(kept);
      });

      function peaksNear(anchor) {
        var group = [anchor];
        featured.forEach(function (other) {
          if (other !== anchor && haversineKm(anchor.rep, other.rep) <= REGION_KM) group.push(other);
        });
        return group;
      }

      // A neighbor that already has its pair blocks new cards on the far
      // side of the same mountain, where this peak is within 8 km of only one of them.
      var crowded = neighbors.filter(function (neighbor) {
        return peaksNear(neighbor).length >= MAX_PER_REGION;
      });
      var regionFull = neighbors.length >= MAX_PER_REGION || crowded.length > 0;

      if (regionFull) {
        var pool = [];
        (crowded.length ? crowded : neighbors).forEach(function (neighbor) {
          peaksNear(neighbor).forEach(function (item) {
            if (pool.indexOf(item) === -1) pool.push(item);
          });
        });
        var shortest = pool.reduce(function (low, item) {
          return elevationOf(item.rep) < elevationOf(low.rep) ? item : low;
        });
        if (elevationOf(massif.rep) > elevationOf(shortest.rep) + ELEVATION_TIE_M) {
          featured = featured.filter(function (item) { return item !== shortest; });
          var survivor = pool.filter(function (item) { return item !== shortest; })[0];
          if (survivor) attach(grouped, survivor, shortest);
          featured.push(massif);
          grouped.set(massif.rep.id, massif.members.slice());
          if (!survivor) attach(grouped, massif, shortest);
          return;
        }
        if (nearest) attach(grouped, nearest, massif);
        return;
      }

      featured.push(massif);
      grouped.set(massif.rep.id, massif.members.slice());
    });

    return featured.map(function (massif) {
      var names = grouped.get(massif.rep.id) || [];
      return {
        ...massif.rep,
        nearbyCount: names.length,
        nearbyNames: names,
      };
    });
  }

  function sortPeaks(peaks, mode) {
    var list = Array.isArray(peaks) ? peaks.slice() : [];
    if (mode === 'chance') {
      return list.sort(byChance).map(function (peak) {
        return { ...peak, nearbyCount: 0, nearbyNames: [] };
      });
    }
    if (mode === 'tallest') return diversify(list, byTallest);
    var maxElev = list.reduce(function (max, peak) {
      return Math.max(max, elevationOf(peak));
    }, 0);
    return diversify(list, byArea(maxElev));
  }

  return {
    MASSIF_KM: MASSIF_KM,
    REGION_KM: REGION_KM,
    MAX_PER_REGION: MAX_PER_REGION,
    haversineKm: haversineKm,
    sortPeaks: sortPeaks,
  };
});
