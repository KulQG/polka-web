const VENDOR = "/vendor/maplibre-gl-6.23.0";
const STYLES = {
  light: "https://tiles.openfreemap.org/styles/positron",
  dark: "https://tiles.openfreemap.org/styles/dark",
};
const CITY = [44.0059, 56.3269];
const SOURCE = "polka-libraries";
const CLUSTER = "polka-library-cluster";
const PIN = "polka-library-pin";
const WAIT_FOR_STYLE_MS = 14000;
const MARKERS = {
  light: { pin: "#5941bf", available: "#19704d", availableBorder: "#fff", cluster: "#5c47bc", border: "#fff", letters: "#fff" },
  dark: { pin: "#d0bdff", available: "#1d7555", availableBorder: "#d7f0e2", cluster: "#cab8ff", border: "#2b223e", letters: "#21153e" },
};
let dependencies;

function stylesheet(href) {
  return new Promise((resolve, reject) => {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    link.onload = resolve;
    link.onerror = () => {
      link.remove();
      reject(new Error("Не удалось загрузить оформление карты"));
    };
    document.head.append(link);
  });
}

function loadDependencies() {
  if (!dependencies) {
    dependencies = Promise.all([
      import(`${VENDOR}/maplibre-gl.mjs`),
      stylesheet(`${VENDOR}/maplibre-gl.css`),
      stylesheet("/maps.css"),
    ])
      .then(([gl]) => gl)
      .catch((error) => {
        dependencies = undefined;
        throw error;
      });
  }
  return dependencies;
}

function position(item) {
  const { latitude, longitude } = item;
  return Number.isFinite(latitude) && Number.isFinite(longitude) &&
    Math.abs(latitude) <= 85 && Math.abs(longitude) <= 180 &&
    (latitude !== 0 || longitude !== 0)
    ? [longitude, latitude]
    : null;
}

function features(markers) {
  return {
    type: "FeatureCollection",
    features: Array.from(markers.values()).flatMap((marker) => {
      const coordinates = position(marker);
      return coordinates ? [{
        type: "Feature",
        id: marker.id,
        geometry: { type: "Point", coordinates },
        properties: { id: marker.id, count: marker.count ?? 0 },
      }] : [];
    }),
  };
}

function addMarkers(map, markers, theme, mode) {
  const colors = MARKERS[theme];
  const clustered = ["has", "point_count"];
  const single = ["!", clustered];
  map.addSource(SOURCE, {
    type: "geojson",
    data: features(markers),
    cluster: true,
    clusterRadius: 40,
    clusterMaxZoom: 14,
  });
  map.addLayer({
    id: CLUSTER, type: "circle", source: SOURCE, filter: clustered,
    paint: {
      "circle-color": colors.cluster,
      "circle-radius": ["step", ["get", "point_count"], 15, 5, 18, 15, 21, 40, 24],
      "circle-stroke-width": 2,
      "circle-stroke-color": colors.border,
      "circle-opacity": 0.96,
    },
  });
  map.addLayer({
    id: PIN, type: "circle", source: SOURCE, filter: single,
    paint: {
      "circle-radius": mode === "results" ? 13 : 7,
      "circle-color": mode === "results" ? colors.available : colors.pin,
      "circle-stroke-width": 2,
      "circle-stroke-color": mode === "results" ? colors.availableBorder : colors.border,
    },
  });
  const symbol = {
    type: "symbol", source: SOURCE,
    paint: { "text-color": colors.letters },
  };
  const labels = {
    "text-font": ["Noto Sans Regular"],
    "text-allow-overlap": true,
    "text-ignore-placement": true,
  };
  map.addLayer({
    ...symbol, id: "polka-library-cluster-label", filter: clustered,
    layout: { ...labels, "text-field": ["concat", "+", ["to-string", ["get", "point_count_abbreviated"]]], "text-size": 12 },
  });
  if (mode === "results") {
    map.addLayer({
      ...symbol, id: "polka-library-availability-label", filter: single,
      paint: { "text-color": "#fff" },
      layout: { ...labels, "text-field": ["to-string", ["get", "count"]], "text-size": 11 },
    });
  }
}

function adaptLabelsAndWater(map, theme) {
  const dark = theme === "dark";
  for (const layer of map.getStyle().layers ?? []) {
    const water = /water|river|ocean|lake/.test(layer.id);
    if (water && layer.type === "fill") {
      map.setPaintProperty(layer.id, "fill-color", dark ? "#173949" : "#c7e0ef");
    }
    if (water && layer.type === "line") {
      map.setPaintProperty(layer.id, "line-color", dark ? "#326479" : "#86afc8");
    }
    const label = layer.layout?.["text-field"];
    if (layer.type !== "symbol" || !label || !JSON.stringify(label).includes("name")) continue;
    map.setLayoutProperty(layer.id, "text-field", [
      "coalesce", ["get", "name:ru"], ["get", "name_ru"], ["get", "name"], label,
    ]);
    if (dark || water) {
      map.setPaintProperty(layer.id, "text-color", water
        ? (dark ? "#bcdfec" : "#426d88")
        : "#d0d5df");
      map.setPaintProperty(layer.id, "text-halo-color", dark ? "#252d38" : "#e4f1f8");
      map.setPaintProperty(layer.id, "text-halo-width", 1.1);
    }
  }
}

function branchChoice(marker, choose) {
  const item = document.createElement("button");
  item.type = "button";
  item.className = "library-map-choice";
  const name = document.createElement("strong");
  name.textContent = marker.name || marker.address || "Библиотека";
  const address = document.createElement("span");
  address.textContent = [marker.name && marker.address, marker.district]
    .filter(Boolean).join(" · ");
  item.append(name, address);
  item.addEventListener("click", () => choose(marker));
  return item;
}

export async function createLibraryMap(container, { onSelect, onError, mode = "picker" } = {}) {
  const gl = await loadDependencies();
  const preference = matchMedia("(prefers-color-scheme: dark)");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  let theme = preference.matches ? "dark" : "light";
  let useSystemTheme = true;
  let markers = new Map();
  let popup;
  let removed = false;
  let timeout;
  let resolveInitial;
  let rejectInitial;
  const initial = new Promise((resolve, reject) => {
    resolveInitial = resolve;
    rejectInitial = reject;
  });

  container.classList.add("library-map-canvas");
  container.classList.toggle("library-map-dark", theme === "dark");
  let map;
  try {
    map = new gl.Map({
      container,
      style: STYLES[theme],
      center: CITY,
      zoom: 10.1,
      minZoom: 4,
      maxZoom: 18,
      attributionControl: false,
      renderWorldCopies: false,
      pitchWithRotate: false,
      dragRotate: false,
      scrollZoom: false,
      locale: {
        "Map.Title": "Карта библиотек Нижнего Новгорода",
        "NavigationControl.ZoomIn": "Увеличить",
        "NavigationControl.ZoomOut": "Уменьшить",
        "AttributionControl.ToggleAttribution": "Источники карты",
      },
    });
  } catch (error) {
    container.classList.remove("library-map-canvas", "library-map-dark");
    throw error;
  }

  map.addControl(new gl.NavigationControl({ showCompass: false, visualizePitch: false }), "top-right");
  map.addControl(new gl.AttributionControl({ compact: false }), "bottom-right");

  function fail(error) {
    if (removed) return;
    if (rejectInitial) {
      rejectInitial(error);
      rejectInitial = null;
    } else {
      destroy();
      onError?.(error);
    }
  }

  function awaitStyle() {
    clearTimeout(timeout);
    timeout = setTimeout(() => fail(new Error("Подложка карты недоступна")), WAIT_FOR_STYLE_MS);
  }

  function styleLoaded() {
    clearTimeout(timeout);
    try {
      adaptLabelsAndWater(map, theme);
      addMarkers(map, markers, theme, mode);
    } catch (error) {
      fail(error);
      return;
    }
    if (resolveInitial) {
      resolveInitial();
      resolveInitial = rejectInitial = null;
    }
  }

  function applyTheme(next) {
    if (removed || !Object.hasOwn(STYLES, next) || next === theme) return;
    theme = next;
    popup?.remove();
    container.classList.toggle("library-map-dark", theme === "dark");
    awaitStyle();
    map.setStyle(STYLES[theme], { diff: false });
  }

  function followTheme(event) {
    if (useSystemTheme) applyTheme(event.matches ? "dark" : "light");
  }

  function choose(marker) {
    popup?.remove();
    onSelect?.(marker);
  }

  async function expand(event) {
    const cluster = event.features?.[0];
    const source = map.getSource(SOURCE);
    if (!cluster || !source) return;
    try {
      const zoom = await source.getClusterExpansionZoom(cluster.properties.cluster_id);
      if (!removed && source === map.getSource(SOURCE)) {
        const camera = { center: cluster.geometry.coordinates, zoom };
        if (reducedMotion.matches) map.jumpTo(camera);
        else map.easeTo({ ...camera, duration: 290 });
      }
    } catch {
      // The layer can be reloaded while the cluster worker is handling a click.
    }
  }

  function selectPin(event) {
    const hits = new Map();
    for (const hit of event.features ?? []) {
      const marker = markers.get(Number(hit.properties.id));
      if (marker) hits.set(marker.id, marker);
    }
    if (hits.size === 1) {
      choose(hits.values().next().value);
    } else if (hits.size > 1) {
      popup?.remove();
      const choices = document.createElement("div");
      choices.className = "library-map-choices";
      for (const marker of hits.values()) choices.append(branchChoice(marker, choose));
      popup = new gl.Popup({ maxWidth: "260px", focusAfterOpen: true })
        .setLngLat(event.lngLat).setDOMContent(choices).addTo(map);
    }
  }

  function resize() {
    if (!removed) map.resize();
  }

  function destroy() {
    if (removed) return;
    removed = true;
    clearTimeout(timeout);
    preference.removeEventListener("change", followTheme);
    popup?.remove();
    map.remove();
    container.classList.remove("library-map-canvas", "library-map-dark");
  }

  function fit(items = [...markers.values()]) {
    const points = items.map(position).filter(Boolean);
    if (!points.length || removed) return;
    resize();
    const padding = Math.min(42, Math.max(12, Math.floor(
      Math.min(container.clientWidth, container.clientHeight) / 9,
    )));
    map.fitBounds(points.reduce((bounds, point) => bounds.extend(point),
      new gl.LngLatBounds(points[0], points[0])), {
      padding,
      maxZoom: points.length === 1 ? 14.2 : 13,
      duration: reducedMotion.matches ? 0 : 360,
    });
  }

  const cursor = (value) => () => { map.getCanvas().style.cursor = value; };
  map.on("style.load", styleLoaded);
  map.on("click", CLUSTER, expand);
  map.on("click", PIN, selectPin);
  for (const layer of [CLUSTER, PIN]) {
    map.on("mouseenter", layer, cursor("pointer"));
    map.on("mouseleave", layer, cursor(""));
  }
  map.on("webglcontextlost", () => fail(new Error("Потеряно подключение к браузерной карте")));
  preference.addEventListener("change", followTheme);
  awaitStyle();

  try {
    await initial;
  } catch (error) {
    destroy();
    throw error;
  }

  return {
    setMarkers(items) {
      if (removed) return;
      markers = new Map(items.map((item) => [Number(item.id), { ...item, id: Number(item.id) }]));
      map.getSource(SOURCE)?.setData(features(markers));
    },
    setTheme(next) {
      useSystemTheme = false;
      applyTheme(next);
    },
    fit, resize, destroy,
  };
}