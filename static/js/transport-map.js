const TransportationMap = {
  map: null,
  points: [],
  twinMarkers: [],
  activeLayer: 'all',
  selectedCoordinates: null,
  selectedMarker: null,
  fuelMarkers: [],
  evMarkers: [],
  pendingTwinAction: null,

  init() {
    if (this.map) {
      this.map.resize();
      if (this.pendingTwinAction) {
        const action = this.pendingTwinAction;
        this.pendingTwinAction = null;
        this.applyTwinAction(action);
      }
    } else if (!this.loading) {
      this.loading = this.setup().finally(() => { this.loading = null; });
    }
  },

  async setup() {
    const container = document.getElementById('transport-map');
    if (!container) return;
    if (typeof maplibregl === 'undefined') {
      container.textContent = 'Map library could not be loaded. Check connectivity and reload.';
      return;
    }

    try {
      const [mapResponse, twinResponse] = await Promise.all([
        fetch('/api/transport/map'),
        fetch('/api/twin/overview'),
      ]);
      const mapData = await mapResponse.json();
      this.points = mapData.points || [];

      if (twinResponse.ok) {
        const twinData = await twinResponse.json();
        this.twinMarkers = twinData.twin_markers || [];
        this.updateTwinCards(twinData);
      }

      this.map = new maplibregl.Map({
        container: 'transport-map',
        style: {
          version: 8,
          sources: {
            osm: {
              type: 'raster',
              tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
              tileSize: 256,
              attribution: '&copy; OpenStreetMap contributors'
            }
          },
          layers: [{
            id: 'osm',
            type: 'raster',
            source: 'osm'
          }]
        },
        center: mapData.center ? [mapData.center[1], mapData.center[0]] : [78.4867, 17.3850],
        zoom: mapData.zoom || 10
      });

      this.map.addControl(new maplibregl.NavigationControl(), 'top-right');
      this.map.addControl(new maplibregl.FullscreenControl(), 'top-right');

      this.map.on('load', () => {
        this.renderPoints(this.activeLayer);
        if (this.pendingTwinAction) {
          const action = this.pendingTwinAction;
          this.pendingTwinAction = null;
          this.applyTwinAction(action);
        }
      });
      this.map.on('click', event => this.selectLocation(event.lngLat.lat, event.lngLat.lng));

      document.querySelectorAll('.transport-layer-btn').forEach(button => {
        button.addEventListener('click', () => {
          document.querySelectorAll('.transport-layer-btn').forEach(b => b.classList.remove('active'));
          button.classList.add('active');
          this.activeLayer = button.dataset.layer;
          this.renderPoints(this.activeLayer);
        });
      });

      document.getElementById('transport-route-btn')?.addEventListener('click', () => this.calculateRoute());
      document.getElementById('transport-fuel-search-btn')?.addEventListener('click', () => this.findFuelStations());
      document.getElementById('transport-ev-search-btn')?.addEventListener('click', () => this.findEvStations());
      document.getElementById('transport-geolocate-btn')?.addEventListener('click', () => this.useMyLocation());
      document.getElementById('twin-refresh-btn')?.addEventListener('click', () => this.refreshTwin());
      document.getElementById('twin-ask-ai-btn')?.addEventListener('click', () => {
        if (typeof ChatModule !== 'undefined') {
          const prompt = this.selectedCoordinates
            ? `What is the current Urban Digital Twin status and weather/AQI near ${this.selectedCoordinates.latitude.toFixed(4)}, ${this.selectedCoordinates.longitude.toFixed(4)}?`
            : 'What is the current Urban Digital Twin status for Hyderabad?';
          ChatModule.openWithPrompt(prompt);
        }
      });
      this.loadToolStatus();
    } catch (error) {
      container.innerHTML = '<p>Urban Digital Twin map could not be loaded.</p>';
      console.warn(error);
    }
  },

  async refreshTwin() {
    const coords = this.selectedCoordinates || { latitude: 17.3850, longitude: 78.4867 };
    const params = new URLSearchParams({
      latitude: coords.latitude,
      longitude: coords.longitude,
    });
    try {
      const res = await fetch(`/api/twin/overview?${params}`);
      if (!res.ok) return;
      const twinData = await res.json();
      this.twinMarkers = twinData.twin_markers || [];
      this.updateTwinCards(twinData);
      this.renderPoints(this.activeLayer);
      if (typeof HYBO !== 'undefined' && HYBO.showToast) {
        HYBO.showToast('Urban Digital Twin telemetry refreshed.');
      }
    } catch (err) {
      console.warn('Twin refresh failed', err);
    }
  },

  updateTwinCards(twinData) {
    const env = twinData.environment;
    const envCard = document.getElementById('twin-env-card');
    if (envCard && env) {
      const val = envCard.querySelector('.twin-kpi-value');
      const meta = envCard.querySelector('.twin-kpi-meta');
      if (env.status === 'ok') {
        val.textContent = `${env.temperature_c ?? '--'}°C · AQI ${env.us_aqi ?? '--'} (${env.aqi_category})`;
        meta.textContent = `Rain ${env.precipitation_mm ?? 0} mm · ${env.monsoon_alert} · Open-Meteo`;
      } else {
        val.textContent = 'Live telemetry unavailable';
        meta.textContent = env.reason || 'Offline fallback';
      }
    }

    const water = twinData.water;
    const waterCard = document.getElementById('twin-water-card');
    if (waterCard && water) {
      waterCard.querySelector('.twin-kpi-value').textContent = `${(water.nodes || []).length} Reservoirs / Hubs`;
      waterCard.querySelector('.twin-kpi-meta').textContent = water.freshness || 'HMWSSB (155313)';
    }

    const power = twinData.power;
    const powerCard = document.getElementById('twin-power-card');
    if (powerCard && power) {
      powerCard.querySelector('.twin-kpi-value').textContent = `${(power.nodes || []).length} Grid Substations`;
      powerCard.querySelector('.twin-kpi-meta').textContent = power.freshness || 'TSSPDCL (1912)';
    }

    const hotspots = twinData.civic_hotspots;
    const civicCard = document.getElementById('twin-civic-card');
    if (civicCard && hotspots) {
      civicCard.querySelector('.twin-kpi-value').textContent = `${hotspots.total_reports ?? 0} Active Drafts`;
      civicCard.querySelector('.twin-kpi-meta').textContent = `Across ${hotspots.districts_count ?? 0} district(s) · Anonymized`;
    }
  },

  async selectLocation(latitude, longitude) {
    this.selectedCoordinates = { latitude, longitude };
    const label = document.getElementById('fuel-search-location');
    if (label) {
      label.textContent = `Selected map point: ${latitude.toFixed(5)}, ${longitude.toFixed(5)}`;
    }
    if (this.selectedMarker) this.selectedMarker.remove();
    if (this.map) {
      this.selectedMarker = new maplibregl.Marker({ color: '#b91c1c' })
        .setLngLat([longitude, latitude])
        .setPopup(new maplibregl.Popup().setText('Selected twin & station search location'))
        .addTo(this.map);
    }
    try {
      const envRes = await fetch(`/api/twin/environment?latitude=${latitude}&longitude=${longitude}`);
      if (envRes.ok) {
        const env = await envRes.json();
        this.updateTwinCards({ environment: env });
      }
    } catch {
      // Optional live telemetry update
    }
  },

  useMyLocation() {
    const result = document.getElementById('transport-fuel-result');
    if (!navigator.geolocation) {
      result.textContent = 'This browser does not support location sharing.';
      return;
    }

    result.textContent = 'Waiting for your location permission...';
    navigator.geolocation.getCurrentPosition(
      position => {
        const { latitude, longitude } = position.coords;
        this.selectLocation(latitude, longitude);
        this.map?.flyTo({ center: [longitude, latitude], zoom: 14 });
        result.textContent = 'Location selected. Searching nearby fuel stations...';
        this.findFuelStations();
      },
      error => {
        result.textContent = error.code === error.PERMISSION_DENIED
          ? 'Location permission was denied. Click a point on the map instead.'
          : 'Unable to retrieve your location. Click a point on the map instead.';
      },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 }
    );
  },

  async findFuelStations() {
    const result = document.getElementById('transport-fuel-result');
    if (!this.selectedCoordinates) {
      result.textContent = 'Click a point on the map or use your location first.';
      return;
    }
    const params = new URLSearchParams(this.selectedCoordinates);
    result.textContent = 'Searching OpenStreetMap for nearby fuel stations...';
    try {
      const response = await fetch(`/api/transport/fuel-stations?${params}`);
      const data = await response.json();
      this.showFuelStations(data);
    } catch (error) {
      result.textContent = 'Fuel station lookup failed. Try again shortly.';
    }
  },

  async findEvStations() {
    const result = document.getElementById('transport-fuel-result');
    if (!this.selectedCoordinates) {
      result.textContent = 'Click a point on the map or use your location first.';
      return;
    }
    const params = new URLSearchParams(this.selectedCoordinates);
    result.textContent = 'Searching OpenStreetMap for nearby EV charging stations...';
    try {
      const response = await fetch(`/api/transport/ev-charging?${params}`);
      const data = await response.json();
      this.showEvStations(data);
    } catch (error) {
      result.textContent = 'EV charging station lookup failed. Try again shortly.';
    }
  },

  showFuelStations(data) {
    const result = document.getElementById('transport-fuel-result');
    this.fuelMarkers.forEach(marker => marker.remove());
    this.fuelMarkers = [];
    if (data.status !== 'ok') {
      result.textContent = data.reason || 'No mapped fuel stations found nearby.';
      return;
    }

    this.fuelMarkers = data.stations.map(station => {
      const marker = new maplibregl.Marker({ color: '#15803d' })
        .setLngLat([station.longitude, station.latitude])
        .setPopup(new maplibregl.Popup({ offset: 18 }).setHTML(
          `<strong>${this.escapeHtml(station.name)}</strong>` +
          `<br>${station.distance_meters} m straight-line distance` +
          `<br><a href="${this.escapeHtml(station.osm_url)}" target="_blank" rel="noopener">OpenStreetMap entry</a>`
        ))
        .addTo(this.map);
      return marker;
    });

    const closest = data.stations[0];
    result.innerHTML = closest
      ? `<strong>Nearest mapped station:</strong> ${this.escapeHtml(closest.name)} ` +
        `(${closest.distance_meters} m straight-line). ` +
        `Retrieved ${this.escapeHtml(data.retrieved_at)}. ` +
        `<small>OSM may be incomplete; verify hours and fuel availability.</small>`
      : 'No mapped stations found in this search radius.';
  },

  showEvStations(data) {
    const result = document.getElementById('transport-fuel-result');
    this.evMarkers.forEach(marker => marker.remove());
    this.evMarkers = [];
    if (data.status !== 'ok') {
      result.textContent = data.reason || 'No mapped EV charging stations found nearby.';
      return;
    }

    if (this.map) {
      this.evMarkers = data.stations.map(station => new maplibregl.Marker({ color: '#7c3aed' })
        .setLngLat([station.longitude, station.latitude])
        .setPopup(new maplibregl.Popup({ offset: 18 }).setHTML(
          `<strong>⚡ ${this.escapeHtml(station.name)}</strong>` +
          `<br>${station.distance_meters} m straight-line distance` +
          `<br><a href="${this.escapeHtml(station.osm_url)}" target="_blank" rel="noopener">OpenStreetMap entry</a>`
        ))
        .addTo(this.map));
    }

    const closest = data.stations[0];
    result.innerHTML = closest
      ? `<strong>Nearest EV charger:</strong> ${this.escapeHtml(closest.name)} ` +
        `(${closest.distance_meters} m straight-line). ` +
        `<small>Verify connector compatibility before travelling.</small>`
      : 'No EV charging stations found in this search radius.';
  },

  applyTwinAction(twinData) {
    if (!twinData) return;
    if (!this.map) {
      this.pendingTwinAction = twinData;
      return;
    }
    if (twinData.overview) {
      this.twinMarkers = twinData.overview.twin_markers || this.twinMarkers;
      this.updateTwinCards(twinData.overview);
    }
    if (twinData.highlight_layer) {
      this.activeLayer = twinData.highlight_layer;
      document.querySelectorAll('.transport-layer-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.layer === twinData.highlight_layer);
      });
      this.renderPoints(this.activeLayer);
    }
    if (Array.isArray(twinData.center) && twinData.center.length === 2) {
      this.map.flyTo({ center: [twinData.center[1], twinData.center[0]], zoom: twinData.zoom || 11 });
    }
    if (twinData.action === 'show_ev_stations' && Array.isArray(twinData.stations)) {
      this.showEvStations({ status: twinData.stations.length ? 'ok' : 'no_results', stations: twinData.stations });
    }
  },

  renderPoints(layer) {
    if (!this.map) return;

    document.querySelectorAll('.transport-marker').forEach(marker => marker.remove());
    const allItems = [
      ...this.points.map(p => ({ ...p, kind: 'transport' })),
      ...this.twinMarkers.map(m => ({ ...m, kind: 'twin' })),
    ];
    const visible = allItems.filter(point => layer === 'all' || point.layer === layer);

    visible.forEach(point => {
      const element = document.createElement('button');
      element.type = 'button';
      element.className = `transport-marker ${point.layer}`;
      element.title = point.name;
      const badgeMap = { metro: 'M', airport: 'A', bus: 'B', water: 'W', power: 'P', civic: 'C' };
      element.textContent = badgeMap[point.layer] || '•';

      const subtitle = point.detail
        ? this.escapeHtml(point.detail)
        : this.escapeHtml((point.type || point.layer).replaceAll('_', ' '));

      const popup = new maplibregl.Popup({ offset: 18 }).setHTML(
        `<strong>${this.escapeHtml(point.name)}</strong>` +
        `<br><small>${subtitle}</small>` +
        (point.source_url ? `<br><a href="${this.escapeHtml(point.source_url)}" target="_blank" rel="noopener">Official source</a>` : '')
      );

      new maplibregl.Marker({ element })
        .setLngLat([point.longitude, point.latitude])
        .setPopup(popup)
        .addTo(this.map);
    });
  },

  async calculateRoute() {
    const [originLat, originLng, destinationLat, destinationLng] = [
      'route-origin-lat', 'route-origin-lng', 'route-destination-lat', 'route-destination-lng'
    ].map(id => document.getElementById(id).valueAsNumber);
    const result = document.getElementById('transport-route-result');

    if (![originLat, originLng, destinationLat, destinationLng].every(Number.isFinite)) {
      result.textContent = 'Enter valid origin and destination coordinates.';
      return;
    }

    const params = new URLSearchParams({
      origin_latitude: originLat,
      origin_longitude: originLng,
      destination_latitude: destinationLat,
      destination_longitude: destinationLng,
    });

    try {
      const response = await fetch(`/api/transport/route?${params}`, { method: 'POST' });
      const data = await response.json();
      if (data.status === 'ok') {
        const km = (data.distance_meters / 1000).toFixed(1);
        const minutes = Math.round(data.duration_seconds / 60);
        result.innerHTML =
          `<strong>Distance:</strong> ${km} km<br>` +
          `<strong>Estimated duration:</strong> ${minutes} minutes<br>` +
          `<small>Provider: ${this.escapeHtml(data.provider)}. Retrieved ${this.escapeHtml(data.retrieved_at)}.</small>`;

        if (data.geometry && this.map.getSource('hybo-route')) {
          this.map.removeLayer('hybo-route-layer');
          this.map.removeSource('hybo-route');
        }
        if (data.geometry) {
          this.map.addSource('hybo-route', {
            type: 'geojson',
            data: { type: 'Feature', properties: {}, geometry: data.geometry }
          });
          this.map.addLayer({
            id: 'hybo-route-layer',
            type: 'line',
            source: 'hybo-route',
            paint: { 'line-color': '#2563eb', 'line-width': 5 }
          });
          this.map.fitBounds([
            [Math.min(originLng, destinationLng), Math.min(originLat, destinationLat)],
            [Math.max(originLng, destinationLng), Math.max(originLat, destinationLat)]
          ], { padding: 50 });
        }
      } else {
        result.innerHTML =
          `<strong>${this.escapeHtml(data.status.replaceAll('_', ' '))}</strong><br>` +
          `${this.escapeHtml(data.reason || 'No route result is available.')}`;
      }
    } catch (error) {
      result.textContent = 'Route request could not be completed.';
    }
  },

  async loadToolStatus() {
    try {
      const response = await fetch('/api/transport/tools');
      const data = await response.json();
      const container = document.getElementById('transport-tool-status');
      if (!container) return;
      const providerRequired = data.tools.filter(tool => tool.status.includes('provider')).length;
      container.innerHTML =
        `<strong>Urban Twin &amp; MCP Capabilities:</strong> ${data.tools.length} transport tools + ` +
        `live Open-Meteo environment, HMWSSB water, TSSPDCL power, and Civic Pulse layers · ` +
        `${providerRequired} optional external feeds`;
    } catch (error) {
      console.warn('Transport tool status unavailable', error);
    }
  },

  escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, character => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[character]);
  }
};
