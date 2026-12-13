import { useEffect, useMemo, useRef, useState } from 'react';
import cytoscape from 'cytoscape';
import { Loader2, Maximize2, Network, X, ZoomIn, ZoomOut } from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type LinkGraphEdge,
  type LinkGraphNode,
  type LinkGraphResult,
  type TopEntitiesResult,
} from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  inputClass,
  primaryButton,
  secondaryButton,
} from '../lib/ui';
import {
  buildTimeRangeParams,
  formatLocalRangeLabel,
  TimeRangeInputs,
} from './TimeRangeInputs';

type LayoutMode = 'concentric' | 'cose' | 'breadthfirst';

const KIND_META: Record<
  LinkGraphNode['kind'],
  { title: string; color: string; shape: string; badgeClass: string }
> = {
  SUBSCRIBER: {
    title: 'Phone Number',
    color: '#2563eb',
    shape: 'ellipse',
    badgeClass: 'bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-200',
  },
  IMEI: {
    title: 'Phone Device (IMEI)',
    color: '#d97706',
    shape: 'diamond',
    badgeClass: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200',
  },
  CELL: {
    title: 'Cell Tower',
    color: '#7c3aed',
    shape: 'triangle',
    badgeClass: 'bg-violet-100 text-violet-800 dark:bg-violet-950 dark:text-violet-200',
  },
  IP: {
    title: 'Internet IP',
    color: '#059669',
    shape: 'round-rectangle',
    badgeClass: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200',
  },
};

function cleanEntityId(id: string): string {
  const idx = id.indexOf(':');
  return idx >= 0 ? id.slice(idx + 1) : id;
}

function formatDuration(sec: number): string {
  const s = Math.round(sec);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem > 0 ? `${m}m ${rem}s` : `${m}m`;
}

function describeEdge(edge: LinkGraphEdge): string {
  const src = cleanEntityId(edge.source);
  const dst = cleanEntityId(edge.target);
  if (edge.kind === 'CALL') {
    return `${src} called ${dst} ${edge.weight} time${edge.weight === 1 ? '' : 's'} (${formatDuration(edge.total_duration_sec)} total)`;
  }
  if (edge.kind === 'USES_IMEI') {
    return `${src} used handset IMEI ${dst} across ${edge.weight} record${edge.weight === 1 ? '' : 's'}${edge.alert ? ' (flagged: multiple SIMs on this device)' : ''}`;
  }
  if (edge.kind === 'OBSERVED_AT_CELL') {
    return `${src} connected to tower ${dst} (${edge.weight} sighting${edge.weight === 1 ? '' : 's'})`;
  }
  return `${src} opened ${edge.weight} IP session${edge.weight === 1 ? '' : 's'} to ${dst}`;
}

function buildLayoutOptions(
  layoutMode: LayoutMode,
  focalId: string | null,
): cytoscape.LayoutOptions {
  if (layoutMode === 'concentric') {
    return {
      name: 'concentric',
      animate: true,
      animationDuration: 450,
      animationEasing: 'ease-out',
      padding: 40,
      minNodeSpacing: 45,
      concentric: (node) => {
        if (focalId && node.id() === focalId) return 100;
        if (node.data('alert') === 'yes') return 70;
        return Number(node.data('degree') || 1);
      },
      levelWidth: () => 2,
    };
  }
  if (layoutMode === 'breadthfirst') {
    return {
      name: 'breadthfirst',
      directed: true,
      animate: true,
      animationDuration: 450,
      animationEasing: 'ease-out',
      padding: 40,
      spacingFactor: 1.35,
    };
  }
  return {
    name: 'cose',
    animate: false,
    padding: 45,
    nodeRepulsion: () => 18000,
    idealEdgeLength: () => 120,
    edgeElasticity: () => 80,
  };
}

export function NetworkGraphPanel({
  caseId,
  initialSubscriber = '',
  initialStartTime = '',
  initialEndTime = '',
  onTimeRangeChange,
}: {
  caseId: string;
  initialSubscriber?: string;
  initialStartTime?: string;
  initialEndTime?: string;
  onTimeRangeChange?: (startTime: string, endTime: string) => void;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const cyRef = useRef<cytoscape.Core | null>(null);
  const layoutRef = useRef<cytoscape.Layouts | null>(null);

  const [subscriber, setSubscriber] = useState(initialSubscriber);
  const [suggestions, setSuggestions] = useState<TopEntitiesResult>({ subscribers: [], cells: [] });
  const [startTime, setStartTime] = useState(initialStartTime);
  const [endTime, setEndTime] = useState(initialEndTime);
  const [maxNodes, setMaxNodes] = useState(25);
  const [layoutMode, setLayoutMode] = useState<LayoutMode>('concentric');
  const [showCalls, setShowCalls] = useState(true);
  const [showImei, setShowImei] = useState(true);
  const [showCells, setShowCells] = useState(false);
  const [showIps, setShowIps] = useState(false);

  const [graph, setGraph] = useState<LinkGraphResult | null>(null);
  const [selectedNode, setSelectedNode] = useState<LinkGraphNode | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<LinkGraphEdge | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  function updateTimeRange(nextStart: string, nextEnd: string) {
    setStartTime(nextStart);
    setEndTime(nextEnd);
    onTimeRangeChange?.(nextStart, nextEnd);
  }

  async function load(opts?: {
    subscriber?: string;
    startTime?: string;
    endTime?: string;
  }) {
    setLoading(true);
    setError('');
    setSelectedNode(null);
    setSelectedEdge(null);
    const targetSub = (opts?.subscriber ?? subscriber).trim();
    const targetStart = opts?.startTime ?? startTime;
    const targetEnd = opts?.endTime ?? endTime;
    try {
      const timeParams = buildTimeRangeParams(targetStart, targetEnd);
      const { data } = await apiClient.get<LinkGraphResult>(
        `/cases/${caseId}/analytics/graph`,
        {
          params: {
            ...(targetSub ? { subscriber_id: targetSub } : {}),
            ...timeParams,
            max_nodes: maxNodes,
          },
        },
      );
      setGraph(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    apiClient.get<TopEntitiesResult>(`/cases/${caseId}/analytics/top-entities`)
      .then(({ data }) => setSuggestions(data))
      .catch((requestError: unknown) => setError(errorMessage(requestError)));
    void load({
      subscriber: initialSubscriber,
      startTime: initialStartTime,
      endTime: initialEndTime,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseId]);

  const filteredGraph = useMemo(() => {
    if (!graph) return { nodes: [], edges: [] };
    const allowedEdgeKinds = new Set<LinkGraphEdge['kind']>();
    if (showCalls) allowedEdgeKinds.add('CALL');
    if (showImei) allowedEdgeKinds.add('USES_IMEI');
    if (showCells) allowedEdgeKinds.add('OBSERVED_AT_CELL');
    if (showIps) allowedEdgeKinds.add('IP_SESSION');

    const edges = graph.edges.filter((edge) => allowedEdgeKinds.has(edge.kind));
    const connectedIds = new Set<string>();
    edges.forEach((edge) => {
      connectedIds.add(edge.source);
      connectedIds.add(edge.target);
    });
    const nodes = graph.nodes.filter((node) => connectedIds.has(node.id));
    return { nodes, edges };
  }, [graph, showCalls, showImei, showCells, showIps]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !graph || filteredGraph.nodes.length === 0) return;

    const nodeMap = new Map(filteredGraph.nodes.map((n) => [n.id, n]));
    const edgeMap = new Map(filteredGraph.edges.map((e) => [e.id, e]));
    const focalId = graph.subscriber_id ? `SUB:${graph.subscriber_id}` : null;

    const cy = cytoscape({
      container: el,
      elements: [
        ...filteredGraph.nodes.map((node) => {
          const isFocal = focalId === node.id;
          const isImeiAlert = node.kind === 'IMEI' && node.alert;
          return {
            data: {
              id: node.id,
              label: node.label,
              kind: node.kind,
              shape: KIND_META[node.kind]?.shape || 'ellipse',
              alert: node.alert ? 'yes' : 'no',
              focal: isFocal ? 'yes' : 'no',
              degree: node.degree,
              bg: isImeiAlert
                ? '#ef4444'
                : isFocal
                  ? '#0ea5e9'
                  : KIND_META[node.kind]?.color || '#64748b',
              size: isFocal ? 50 : Math.min(44, 28 + node.degree * 2),
            },
          };
        }),
        ...filteredGraph.edges.map((edge) => ({
          data: {
            id: edge.id,
            source: edge.source,
            target: edge.target,
            label: edge.label,
            kind: edge.kind,
            width: Math.min(5, 1.8 + Math.log2(edge.weight + 1)),
            lineColor: edge.alert
              ? '#f87171'
              : edge.kind === 'CALL'
                ? '#60a5fa'
                : edge.kind === 'USES_IMEI'
                  ? '#fbbf24'
                  : edge.kind === 'OBSERVED_AT_CELL'
                    ? '#a78bfa'
                    : '#34d399',
            lineStyle: edge.kind === 'CALL' ? 'solid' : 'dashed',
          },
        })),
      ],
      style: [
        {
          selector: 'node',
          style: {
            label: 'data(label)',
            shape: 'data(shape)' as unknown as cytoscape.Css.NodeShape,
            'background-color': 'data(bg)',
            color: '#f8fafc',
            'font-size': 11,
            'font-weight': 600,
            'text-valign': 'bottom',
            'text-margin-y': 6,
            'text-background-color': '#0b1220',
            'text-background-opacity': 0.85,
            'text-background-padding': '3px',
            'text-background-shape': 'roundrectangle',
            width: 'data(size)',
            height: 'data(size)',
            'border-width': 2,
            'border-color': '#0b1220',
          },
        },
        {
          selector: 'node[focal="yes"]',
          style: {
            'border-width': 4,
            'border-color': '#ffffff',
            'font-size': 12,
          },
        },
        {
          selector: 'node[alert="yes"]',
          style: {
            'border-width': 3,
            'border-color': '#facc15',
          },
        },
        {
          selector: 'edge',
          style: {
            label: 'data(label)',
            width: 'data(width)',
            'line-color': 'data(lineColor)',
            'target-arrow-color': 'data(lineColor)',
            'target-arrow-shape': 'triangle',
            'arrow-scale': 0.9,
            'curve-style': 'bezier',
            'line-style': 'data(lineStyle)' as unknown as 'solid',
            'font-size': 9,
            color: '#cbd5e1',
            'text-background-color': '#0b1220',
            'text-background-opacity': 0.8,
            'text-background-padding': '2px',
          },
        },
        {
          selector: '.dimmed',
          style: {
            opacity: 0.16,
          },
        },
        {
          selector: ':selected',
          style: {
            'border-width': 4,
            'border-color': '#fde047',
            'line-color': '#fde047',
            'target-arrow-color': '#fde047',
            opacity: 1,
          },
        },
      ],
    });

    let destroyed = false;
    function clearHighlight() {
      cy.elements().removeClass('dimmed');
    }

    cy.on('tap', 'node', (evt) => {
      if (destroyed) return;
      const target = evt.target;
      const id = target.id() as string;
      const neighborhood = target.closedNeighborhood();
      cy.elements().addClass('dimmed');
      neighborhood.removeClass('dimmed');
      setSelectedEdge(null);
      setSelectedNode(nodeMap.get(id) ?? null);
    });

    cy.on('tap', 'edge', (evt) => {
      if (destroyed) return;
      const target = evt.target;
      const id = target.id() as string;
      cy.elements().addClass('dimmed');
      target.removeClass('dimmed');
      target.connectedNodes().removeClass('dimmed');
      setSelectedNode(null);
      setSelectedEdge(edgeMap.get(id) ?? null);
    });

    cy.on('tap', (evt) => {
      if (!destroyed && evt.target === cy) {
        clearHighlight();
        setSelectedNode(null);
        setSelectedEdge(null);
      }
    });

    cyRef.current = cy;
    return () => {
      destroyed = true;
      try {
        layoutRef.current?.stop();
        layoutRef.current = null;
        cy.stop(false, true);
      } catch {
        // Ignore teardown race while animations settle
      }
      cy.destroy();
      cyRef.current = null;
    };
  }, [graph, filteredGraph]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy || !graph || filteredGraph.nodes.length === 0) return;
    const focalId = graph.subscriber_id ? `SUB:${graph.subscriber_id}` : null;
    try {
      layoutRef.current?.stop();
      cy.stop(false, true);
    } catch {
      // Ignore layout stop race
    }
    const layout = cy.layout(buildLayoutOptions(layoutMode, focalId));
    layoutRef.current = layout;
    layout.run();
  }, [graph, filteredGraph, layoutMode]);

  const neighborEdges = useMemo(() => {
    if (!selectedNode) return [];
    return filteredGraph.edges.filter(
      (e) => e.source === selectedNode.id || e.target === selectedNode.id,
    );
  }, [selectedNode, filteredGraph.edges]);

  const layerToggles = [
    { label: 'Calls', active: showCalls, toggle: () => setShowCalls((v) => !v), dot: 'bg-blue-500' },
    { label: 'Devices (IMEI)', active: showImei, toggle: () => setShowImei((v) => !v), dot: 'bg-amber-500' },
    { label: 'Cell Towers', active: showCells, toggle: () => setShowCells((v) => !v), dot: 'bg-violet-500' },
    { label: 'Internet IPs', active: showIps, toggle: () => setShowIps((v) => !v), dot: 'bg-emerald-500' },
  ];

  return (
    <div className="tt-enter space-y-4">
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      <div className={`${cardClass} space-y-3`}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void load();
          }}
          className="space-y-3"
        >
          <div className="grid gap-3 md:grid-cols-3 md:items-end">
            <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
              Focus phone number (blank = whole case top links)
              <input
                className={`${inputClass} mt-1 font-mono`}
                placeholder="Subscriber identifier (optional)"
                value={subscriber}
                onChange={(e) => setSubscriber(e.target.value)}
              />
            </label>
            <TimeRangeInputs
              startTime={startTime}
              endTime={endTime}
              onStartChange={(val) => updateTimeRange(val, endTime)}
              onEndChange={(val) => updateTimeRange(startTime, val)}
            />
          </div>
          <div className="flex flex-wrap items-end justify-between gap-3">
            <label className="w-44 text-xs font-medium text-slate-600 dark:text-slate-300">
              Max items
              <select
                className={`${inputClass} mt-1`}
                value={maxNodes}
                onChange={(e) => setMaxNodes(Number(e.target.value))}
              >
                <option value={15}>15 (Cleanest)</option>
                <option value={25}>25 (Balanced)</option>
                <option value={45}>45 (Detailed)</option>
                <option value={80}>80 (Full)</option>
              </select>
            </label>
            <div className="flex flex-wrap gap-2">
              <button className={primaryButton} disabled={loading}>
                {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Network className="h-4 w-4" />}
                {loading ? 'Loading…' : 'Show connections'}
              </button>
              {(startTime || endTime) && (
                <button
                  type="button"
                  className={secondaryButton}
                  onClick={() => {
                    updateTimeRange('', '');
                    void load({ startTime: '', endTime: '' });
                  }}
                >
                  <X className="h-3.5 w-3.5" />
                  Clear time
                </button>
              )}
            </div>
          </div>
          {(startTime || endTime) && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
              <span className="rounded-full border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-0.5 font-mono text-[11px] font-medium text-cyan-700 dark:text-cyan-300">
                Time filter (local): {formatLocalRangeLabel(startTime, endTime)}
              </span>
              <span className="text-slate-500">Showing links within this UTC-converted timestamp range.</span>
            </div>
          )}
        </form>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200/70 pt-3 dark:border-slate-800">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="mr-1 font-medium text-slate-500">Quick focus:</span>
            {suggestions.subscribers.map((value) => (
              <button
                key={value}
                type="button"
                className={compactSecondaryButton}
                onClick={() => {
                  setSubscriber(value);
                  void load({ subscriber: value });
                }}
              >
                {value}
              </button>
            ))}
            <button type="button" className={compactSecondaryButton} onClick={() => {
              setSubscriber('');
              void load({ subscriber: '' });
            }}>
              Whole case
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="mr-1 font-medium text-slate-500">Show layers:</span>
            {layerToggles.map((item) => (
              <button
                key={item.label}
                type="button"
                onClick={item.toggle}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-medium transition ${
                  item.active
                    ? 'border-sky-500/60 bg-sky-500/10 text-sky-700 dark:text-sky-200'
                    : 'border-slate-300 text-slate-500 opacity-65 dark:border-slate-700'
                }`}
              >
                <span className={`h-2 w-2 rounded-full ${item.dot}`} />
                {item.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_340px]">
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="font-medium text-slate-500">Layout:</span>
              {(
                [
                  ['concentric', 'Ring view'],
                  ['cose', 'Cluster'],
                  ['breadthfirst', 'Hierarchy'],
                ] as const
              ).map(([mode, title]) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => setLayoutMode(mode)}
                  className={
                    layoutMode === mode
                      ? 'rounded-lg bg-sky-600 px-2.5 py-1.5 text-xs font-semibold text-white'
                      : compactSecondaryButton
                  }
                >
                  {title}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                className={compactSecondaryButton}
                aria-label="Zoom in"
                onClick={() => {
                  const cy = cyRef.current;
                  if (cy) cy.animate({ zoom: cy.zoom() * 1.25 }, { duration: 220 });
                }}
              >
                <ZoomIn className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                className={compactSecondaryButton}
                aria-label="Zoom out"
                onClick={() => {
                  const cy = cyRef.current;
                  if (cy) cy.animate({ zoom: cy.zoom() * 0.8 }, { duration: 220 });
                }}
              >
                <ZoomOut className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                className={compactSecondaryButton}
                onClick={() => cyRef.current?.animate({ fit: { eles: cyRef.current.elements(), padding: 36 } }, { duration: 350 })}
              >
                <Maximize2 className="h-3.5 w-3.5" /> Fit
              </button>
            </div>
          </div>

          {graph && filteredGraph.nodes.length === 0 ? (
            <div className="flex h-[480px] items-center justify-center rounded-xl border border-dashed border-slate-300 px-4 text-center text-sm text-slate-500 dark:border-slate-700">
              No links match the selected layers, phone number, or date/time range. Try enabling more layers, clearing the time filter, or clicking <strong>Whole case</strong>.
            </div>
          ) : (
            <div
              ref={containerRef}
              className="h-[480px] w-full rounded-xl border border-slate-800 bg-[#060b14]"
            />
          )}

          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
            <div className="flex flex-wrap items-center gap-3">
              <span>● Phone</span>
              <span>◆ Device IMEI (<span className="font-semibold text-red-500">Red = Multi-SIM alert</span>)</span>
              <span>▲ Tower</span>
              <span>■ IP</span>
            </div>
            <span className="tabular-nums">
              {filteredGraph.nodes.length} nodes · {filteredGraph.edges.length} links
            </span>
          </div>
        </div>

        <aside className={`${cardClass} flex flex-col justify-between space-y-4`}>
          {selectedNode ? (
            <div className="space-y-3">
              <div className="flex items-center justify-between gap-2">
                <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${KIND_META[selectedNode.kind].badgeClass}`}>
                  {KIND_META[selectedNode.kind].title}
                </span>
                {selectedNode.alert && (
                  <span className="rounded-full bg-red-100 px-2 py-0.5 text-xs font-semibold text-red-800 dark:bg-red-950 dark:text-red-200">
                    Alert
                  </span>
                )}
              </div>
              <div>
                <div className="text-xs text-slate-500">Identifier</div>
                <div className="break-all font-mono text-base font-bold">
                  {cleanEntityId(selectedNode.id)}
                </div>
              </div>
              {selectedNode.kind === 'SUBSCRIBER' && (
                <button
                  type="button"
                  className={`${primaryButton} w-full`}
                  onClick={() => {
                    const clean = cleanEntityId(selectedNode.id);
                    setSubscriber(clean);
                    void load({ subscriber: clean });
                  }}
                >
                  Center graph on this number
                </button>
              )}
              <div>
                <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Connections ({neighborEdges.length})
                </div>
                <ul className="max-h-64 space-y-2 overflow-auto text-xs">
                  {neighborEdges.map((edge) => {
                    const other =
                      edge.source === selectedNode.id ? edge.target : edge.source;
                    return (
                      <li
                        key={edge.id}
                        className="cursor-pointer rounded-xl border border-slate-200/80 p-2.5 transition hover:border-sky-500/50 hover:bg-sky-50/40 dark:border-slate-800 dark:hover:bg-slate-800/50"
                        onClick={() => setSelectedEdge(edge)}
                      >
                        <div className="font-mono font-semibold">{cleanEntityId(other)}</div>
                        <div className="text-slate-500">
                          {edge.kind.replaceAll('_', ' ')} · {edge.label}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              </div>
            </div>
          ) : selectedEdge ? (
            <div className="space-y-3">
              <span className="inline-block rounded-full bg-sky-100 px-2.5 py-0.5 text-xs font-semibold text-sky-800 dark:bg-sky-950 dark:text-sky-200">
                Connection details
              </span>
              <p className="text-sm font-medium leading-relaxed">
                {describeEdge(selectedEdge)}
              </p>
              <div>
                <div className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Proof in uploaded files ({selectedEdge.source_refs.length} sample rows)
                </div>
                <div className="max-h-64 space-y-1 overflow-auto rounded-xl bg-slate-50 p-2.5 font-mono text-xs dark:bg-slate-950/70">
                  {selectedEdge.source_refs.map((ref, idx) => (
                    <div key={`${ref.file_id}-${ref.source_row_num}-${idx}`}>
                      Row {ref.source_row_num} · file {ref.file_id?.slice(0, 8)}…
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <div className="space-y-3 text-sm text-slate-600 dark:text-slate-300">
              <h3 className="font-semibold text-slate-900 dark:text-slate-100">How to read this graph</h3>
              <ul className="list-disc space-y-2 pl-4 text-xs leading-relaxed">
                <li><strong>Click any circle or diamond</strong> to highlight only that person&apos;s or phone&apos;s connections and dim everything else.</li>
                <li><strong>Click any connecting arrow</strong> to read a plain-English summary and inspect the exact CSV row numbers.</li>
                <li><strong>Red diamond = SIM swap alert:</strong> the same physical phone (IMEI) was used with more than one SIM card.</li>
                <li>Use <strong>Show layers</strong> above to toggle Cell Towers or Internet IPs on/off without clutter.</li>
              </ul>
            </div>
          )}

          <p className="border-t border-slate-200/70 pt-3 text-[11px] text-slate-500 dark:border-slate-800">
            Connections show imported telecom record associations only; verify leads against source files.
          </p>
        </aside>
      </div>
    </div>
  );
}
