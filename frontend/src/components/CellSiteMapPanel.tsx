import { useEffect, useMemo, useRef, useState } from 'react';
import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { ChevronLeft, ChevronRight, Loader2, MapPin, Pause, Play } from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type TrajectoryPoint,
  type TrajectoryResult,
  type TrajectorySite,
} from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  inputClass,
  primaryButton,
  warnBannerClass,
} from '../lib/ui';

function destPoint(lat: number, lon: number, bearingDeg: number, distanceM: number): [number, number] {
  const R = 6371000;
  const brng = (bearingDeg * Math.PI) / 180;
  const lat1 = (lat * Math.PI) / 180;
  const lon1 = (lon * Math.PI) / 180;
  const d = distanceM / R;
  const lat2 = Math.asin(
    Math.sin(lat1) * Math.cos(d) + Math.cos(lat1) * Math.sin(d) * Math.cos(brng),
  );
  const lon2 =
    lon1 +
    Math.atan2(
      Math.sin(brng) * Math.sin(d) * Math.cos(lat1),
      Math.cos(d) - Math.sin(lat1) * Math.sin(lat2),
    );
  return [(lon2 * 180) / Math.PI, (lat2 * 180) / Math.PI];
}

function buildSectorRing(site: TrajectorySite): [number, number][] {
  const range = Math.min(Math.max(site.estimated_range_m || 1200, 200), 10000);
  const bw = Math.min(Math.max(site.beamwidth_deg || 120, 30), 360);
  if (site.azimuth_deg == null || bw >= 360) {
    const ring: [number, number][] = [];
    for (let deg = 0; deg <= 360; deg += 20) {
      ring.push(destPoint(site.latitude, site.longitude, deg, range));
    }
    return ring;
  }
  const start = site.azimuth_deg - bw / 2;
  const end = site.azimuth_deg + bw / 2;
  const ring: [number, number][] = [[site.longitude, site.latitude]];
  for (let i = 0; i <= 12; i += 1) {
    const angle = start + ((end - start) * i) / 12;
    ring.push(destPoint(site.latitude, site.longitude, angle, range));
  }
  ring.push([site.longitude, site.latitude]);
  return ring;
}

function buildGraticule(sites: TrajectorySite[]) {
  if (sites.length === 0) return { type: 'FeatureCollection' as const, features: [] };
  const lats = sites.map((s) => s.latitude);
  const lons = sites.map((s) => s.longitude);
  const minLat = Math.floor((Math.min(...lats) - 0.1) * 20) / 20;
  const maxLat = Math.ceil((Math.max(...lats) + 0.1) * 20) / 20;
  const minLon = Math.floor((Math.min(...lons) - 0.1) * 20) / 20;
  const maxLon = Math.ceil((Math.max(...lons) + 0.1) * 20) / 20;
  const features = [];
  for (let lat = minLat; lat <= maxLat + 1e-6; lat += 0.05) {
    features.push({
      type: 'Feature' as const,
      properties: {},
      geometry: {
        type: 'LineString' as const,
        coordinates: [
          [minLon, lat],
          [maxLon, lat],
        ],
      },
    });
  }
  for (let lon = minLon; lon <= maxLon + 1e-6; lon += 0.05) {
    features.push({
      type: 'Feature' as const,
      properties: {},
      geometry: {
        type: 'LineString' as const,
        coordinates: [
          [lon, minLat],
          [lon, maxLat],
        ],
      },
    });
  }
  return { type: 'FeatureCollection' as const, features };
}

export function CellSiteMapPanel({
  caseId,
  initialSubscriber = '',
}: {
  caseId: string;
  initialSubscriber?: string;
}) {
  const mapContainerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const [subscriber, setSubscriber] = useState(initialSubscriber);
  const [trajectory, setTrajectory] = useState<TrajectoryResult | null>(null);
  const [sliderIndex, setSliderIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  async function load(subOverride?: string) {
    setLoading(true);
    setError('');
    setPlaying(false);
    const targetSub = (subOverride ?? subscriber).trim();
    try {
      const { data } = await apiClient.get<TrajectoryResult>(
        `/cases/${caseId}/analytics/trajectory`,
        { params: targetSub ? { subscriber_id: targetSub, limit: 500 } : { limit: 500 } },
      );
      setTrajectory(data);
      setSliderIndex(data.points.length > 0 ? data.points.length - 1 : 0);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load(initialSubscriber);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseId]);

  const points: TrajectoryPoint[] = trajectory?.points ?? [];
  const activePoints = useMemo(
    () => (points.length > 0 ? points.slice(0, sliderIndex + 1) : []),
    [points, sliderIndex],
  );
  const currentPoint = points.length > 0 ? points[Math.min(sliderIndex, points.length - 1)] : null;

  useEffect(() => {
    if (!playing || points.length <= 1) return;
    const timer = window.setInterval(() => {
      setSliderIndex((prev) => {
        if (prev >= points.length - 1) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, 650);
    return () => window.clearInterval(timer);
  }, [playing, points.length]);

  useEffect(() => {
    const el = mapContainerRef.current;
    if (!el || !trajectory || trajectory.cell_sites.length === 0) return;

    const sites = trajectory.cell_sites;
    const centerLat = sites.reduce((acc, s) => acc + s.latitude, 0) / sites.length;
    const centerLon = sites.reduce((acc, s) => acc + s.longitude, 0) / sites.length;

    const map = new maplibregl.Map({
      container: el,
      center: [centerLon, centerLat],
      zoom: 11,
      style: {
        version: 8,
        sources: {},
        layers: [
          {
            id: 'offline-bg',
            type: 'background',
            paint: { 'background-color': '#060b14' },
          },
        ],
      },
    });
    map.addControl(new maplibregl.NavigationControl(), 'top-right');

    map.on('load', () => {
      map.addSource('graticule', {
        type: 'geojson',
        data: buildGraticule(sites),
      });
      map.addLayer({
        id: 'graticule-lines',
        type: 'line',
        source: 'graticule',
        paint: { 'line-color': '#1e293b', 'line-width': 1 },
      });

      map.addSource('sectors', {
        type: 'geojson',
        data: {
          type: 'FeatureCollection',
          features: sites.map((site) => ({
            type: 'Feature',
            properties: {
              cell_id: site.cell_id_norm,
              verified: site.verification_status === 'VERIFIED',
            },
            geometry: {
              type: 'Polygon',
              coordinates: [buildSectorRing(site)],
            },
          })),
        },
      });
      map.addLayer({
        id: 'sector-fill',
        type: 'fill',
        source: 'sectors',
        paint: {
          'fill-color': ['case', ['get', 'verified'], '#10b981', '#f59e0b'],
          'fill-opacity': 0.14,
        },
      });
      map.addLayer({
        id: 'sector-outline',
        type: 'line',
        source: 'sectors',
        paint: {
          'line-color': ['case', ['get', 'verified'], '#10b981', '#f59e0b'],
          'line-width': 1,
          'line-opacity': 0.5,
        },
      });

      map.addSource('trajectory', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: 'trajectory-line',
        type: 'line',
        source: 'trajectory',
        paint: {
          'line-color': '#38bdf8',
          'line-width': 2.5,
          'line-dasharray': [2, 1.5],
        },
      });

      map.addSource('towers', {
        type: 'geojson',
        data: {
          type: 'FeatureCollection',
          features: sites.map((site) => ({
            type: 'Feature',
            properties: {
              cell_id: site.cell_id_norm,
              operator: site.operator || 'Unknown',
              address: site.site_address || 'No address',
              status: site.verification_status,
              azimuth: site.azimuth_deg ?? 'Omni',
              range_m: site.estimated_range_m,
            },
            geometry: {
              type: 'Point',
              coordinates: [site.longitude, site.latitude],
            },
          })),
        },
      });
      map.addLayer({
        id: 'tower-dots',
        type: 'circle',
        source: 'towers',
        paint: {
          'circle-radius': 6,
          'circle-color': ['case', ['==', ['get', 'status'], 'VERIFIED'], '#10b981', '#f59e0b'],
          'circle-stroke-width': 1.5,
          'circle-stroke-color': '#060b14',
        },
      });
      map.addLayer({
        id: 'tower-labels',
        type: 'symbol',
        source: 'towers',
        layout: {
          'text-field': ['get', 'cell_id'],
          'text-size': 10,
          'text-offset': [0, 1.2],
        },
        paint: {
          'text-color': '#cbd5e1',
          'text-halo-color': '#060b14',
          'text-halo-width': 1,
        },
      });

      map.addSource('active-point', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: 'active-point-pulse',
        type: 'circle',
        source: 'active-point',
        paint: {
          'circle-radius': 18,
          'circle-color': '#38bdf8',
          'circle-opacity': 0.25,
        },
      });
      map.addLayer({
        id: 'active-point-dot',
        type: 'circle',
        source: 'active-point',
        paint: {
          'circle-radius': 9,
          'circle-color': '#38bdf8',
          'circle-stroke-width': 3,
          'circle-stroke-color': '#ffffff',
        },
      });

      map.on('click', 'tower-dots', (event) => {
        const feature = event.features?.[0];
        if (!feature || feature.geometry.type !== 'Point') return;
        const props = feature.properties ?? {};
        const coords = feature.geometry.coordinates as [number, number];
        new maplibregl.Popup()
          .setLngLat(coords)
          .setHTML(
            `<div style="color:#0f172a;font-size:12px">
              <strong>${props.cell_id}</strong> (${props.status})<br/>
              Operator: ${props.operator}<br/>
              ${props.address}<br/>
              Azimuth: ${props.azimuth}° · Est. range: ${props.range_m}m<br/>
              <em>Reference tower estimate — not GPS</em>
            </div>`,
          )
          .addTo(map);
      });

      const bounds = new maplibregl.LngLatBounds();
      sites.forEach((s) => bounds.extend([s.longitude, s.latitude]));
      map.fitBounds(bounds, { padding: 48, maxZoom: 13, duration: 0 });
    });

    mapRef.current = map;
    let rafId = 0;
    const animatePulse = (ts: number) => {
      if (map.isStyleLoaded() && map.getLayer('active-point-pulse')) {
        const wave = (Math.sin(ts / 380) + 1) / 2;
        map.setPaintProperty('active-point-pulse', 'circle-radius', 12 + wave * 14);
        map.setPaintProperty('active-point-pulse', 'circle-opacity', 0.35 - wave * 0.28);
      }
      rafId = window.requestAnimationFrame(animatePulse);
    };
    rafId = window.requestAnimationFrame(animatePulse);

    return () => {
      window.cancelAnimationFrame(rafId);
      map.remove();
      mapRef.current = null;
    };
  }, [trajectory]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !map.isStyleLoaded()) return;
    const trajSrc = map.getSource('trajectory') as maplibregl.GeoJSONSource | undefined;
    const activeSrc = map.getSource('active-point') as maplibregl.GeoJSONSource | undefined;
    if (trajSrc) {
      trajSrc.setData(
        activePoints.length >= 2
          ? {
              type: 'FeatureCollection',
              features: [
                {
                  type: 'Feature',
                  properties: {},
                  geometry: {
                    type: 'LineString',
                    coordinates: activePoints.map((p) => [p.longitude, p.latitude]),
                  },
                },
              ],
            }
          : { type: 'FeatureCollection', features: [] },
      );
    }
    if (activeSrc) {
      activeSrc.setData(
        currentPoint
          ? {
              type: 'FeatureCollection',
              features: [
                {
                  type: 'Feature',
                  properties: { cell_id: currentPoint.cell_id },
                  geometry: {
                    type: 'Point',
                    coordinates: [currentPoint.longitude, currentPoint.latitude],
                  },
                },
              ],
            }
          : { type: 'FeatureCollection', features: [] },
      );
      if (currentPoint && playing) {
        map.easeTo({
          center: [currentPoint.longitude, currentPoint.latitude],
          duration: 450,
        });
      }
    }
  }, [activePoints, currentPoint, playing]);

  return (
    <div className="tt-enter space-y-4">
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void load();
        }}
        className={`${cardClass} flex flex-wrap items-end gap-3`}
      >
        <label className="min-w-[240px] flex-1 text-xs font-medium text-slate-600 dark:text-slate-300">
          Subscriber for tower trajectory (optional — blank shows all towers)
          <input
            className={`${inputClass} mt-1 font-mono`}
            placeholder="+919876543210"
            value={subscriber}
            onChange={(e) => setSubscriber(e.target.value)}
          />
        </label>
        <button className={primaryButton} disabled={loading}>
          {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <MapPin className="h-4 w-4" />}
          {loading ? 'Loading…' : 'Update map'}
        </button>
      </form>

      <div className={warnBannerClass}>
        <strong>Forensic uncertainty notice:</strong> Plotted points and coverage sectors represent approximate <strong>cell-site network associations</strong>, not precise device GPS coordinates. Air-gapped offline rendering (zero external tile requests).
      </div>

      {!trajectory || trajectory.cell_sites.length === 0 ? (
        <div className={cardClass}>
          <p className="text-sm text-slate-600 dark:text-slate-300">
            No cell-site coordinates are linked to this case yet. Go to the <strong>Evidence</strong> tab, select <strong>Cell-site reference</strong> in the Dataset dropdown, and upload <code className="rounded bg-slate-100 px-1.5 py-0.5 text-xs dark:bg-slate-800">backend/data/cell_site_reference_seed.csv</code> (or your operator tower table).
          </p>
        </div>
      ) : (
        <>
          <div className={cardClass}>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-full bg-emerald-500" /> Verified tower + sector</span>
                <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-full bg-amber-500" /> Unverified / estimated tower</span>
                <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-full bg-sky-400" /> Active time-slider step</span>
              </div>
              <span className="tabular-nums text-slate-500">
                {trajectory.cell_sites.length} mapped towers · {points.length} sequence events
              </span>
            </div>
            <div
              ref={mapContainerRef}
              className="h-[440px] w-full overflow-hidden rounded-xl border border-slate-800"
            />
          </div>

          {points.length > 0 && (
            <div className={`${cardClass} space-y-3`}>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="font-semibold tabular-nums">Trajectory time-slider ({sliderIndex + 1} / {points.length})</h3>
                  {currentPoint && (
                    <p className="text-xs text-slate-500">
                      <strong className="tabular-nums">{currentPoint.timestamp_utc || 'Unknown time'}</strong> ·{' '}
                      <span className="font-mono">{currentPoint.subscriber_id}</span> ·{' '}
                      <span className="font-mono">{currentPoint.cell_id}</span> ({currentPoint.site_address || currentPoint.operator || 'Tower'}) ·{' '}
                      row {currentPoint.source_ref.source_row_num}
                    </p>
                  )}
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    className={compactSecondaryButton}
                    onClick={() => setSliderIndex((i) => Math.max(0, i - 1))}
                    disabled={sliderIndex <= 0}
                  >
                    <ChevronLeft className="h-3.5 w-3.5" /> Prev
                  </button>
                  <button
                    type="button"
                    className={primaryButton}
                    onClick={() => {
                      if (!playing && sliderIndex >= points.length - 1) setSliderIndex(0);
                      setPlaying((p) => !p);
                    }}
                    disabled={points.length <= 1}
                  >
                    {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                    {playing ? 'Pause' : 'Play'}
                  </button>
                  <button
                    type="button"
                    className={compactSecondaryButton}
                    onClick={() => setSliderIndex((i) => Math.min(points.length - 1, i + 1))}
                    disabled={sliderIndex >= points.length - 1}
                  >
                    Next <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
              <input
                type="range"
                min={0}
                max={points.length - 1}
                value={sliderIndex}
                onChange={(e) => {
                  setPlaying(false);
                  setSliderIndex(Number(e.target.value));
                }}
                className="w-full accent-sky-500"
              />
            </div>
          )}

          {trajectory.unmapped_cell_ids.length > 0 && (
            <p className="text-xs text-slate-500">
              Unmapped cell IDs without coordinates in case reference: {trajectory.unmapped_cell_ids.slice(0, 10).join(', ')}
            </p>
          )}
        </>
      )}
    </div>
  );
}
