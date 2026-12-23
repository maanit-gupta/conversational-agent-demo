import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { type GeoPoint, geocodePlace, haversineKm } from '@/lib/places'
import { cn } from '@/lib/utils'

const OSM_TILES = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
const ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
const INDIA_CENTER: [number, number] = [22.5937, 78.9629]

export interface MapPickOption {
  label: string
  onPick: () => void
}

interface CabMapProps {
  pickup?: string | null
  drop?: string | null
  /** Optional selectable location pins (used while asking for pickup/drop). */
  pickOptions?: MapPickOption[]
  disabled?: boolean
  /** When set, draws an animated cab marker along the route. */
  trackingStage?: string | null
  etaLabel?: string | null
  className?: string
}

function isDarkMode(): boolean {
  return typeof document !== 'undefined' && document.documentElement.classList.contains('dark')
}

function brandColor(): string {
  if (typeof window === 'undefined') return '#0f766e'
  return getComputedStyle(document.documentElement).getPropertyValue('--brand').trim() || '#0f766e'
}

function dotIcon(color: string, shape: 'circle' | 'square' = 'circle', size = 14) {
  const radius = shape === 'circle' ? '9999px' : '3px'
  const half = size / 2
  return L.divIcon({
    className: '',
    html: `<div style="width:${size}px;height:${size}px;border-radius:${radius};background:${color};border:2.5px solid #fff;box-shadow:0 1px 6px rgba(0,0,0,0.35);"></div>`,
    iconSize: [size, size],
    iconAnchor: [half, half],
  })
}

function cabIcon(accent: string) {
  return L.divIcon({
    className: '',
    html: `<div style="width:26px;height:26px;border-radius:9999px;background:${accent};border:2px solid #fff;box-shadow:0 2px 8px rgba(0,0,0,0.35);display:grid;place-items:center;color:#fff;font-size:13px;line-height:1;">🚕</div>`,
    iconSize: [26, 26],
    iconAnchor: [13, 13],
  })
}

async function fetchOsrmRoute(
  from: [number, number],
  to: [number, number],
  signal: AbortSignal,
): Promise<{ coords: [number, number][]; distanceKm: number } | null> {
  try {
    const url = `https://router.project-osrm.org/route/v1/driving/${from[1]},${from[0]};${to[1]},${to[0]}?overview=full&geometries=geojson`
    const res = await fetch(url, { signal })
    if (!res.ok) return null
    const data = (await res.json()) as {
      routes?: { distance: number; geometry: { coordinates: [number, number][] } }[]
    }
    const route = data.routes?.[0]
    if (!route?.geometry?.coordinates?.length) return null
    const coords = route.geometry.coordinates.map(([lng, lat]) => [lat, lng] as [number, number])
    return { coords, distanceKm: Math.round((route.distance / 1000) * 10) / 10 }
  } catch {
    return null
  }
}

export function CabMap({
  pickup,
  drop,
  trackingStage,
  etaLabel,
  className,
}: CabMapProps) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const mapRef = useRef<L.Map | null>(null)
  const layerRef = useRef<L.LayerGroup | null>(null)
  const [dark, setDark] = useState(isDarkMode)
  const [routeKm, setRouteKm] = useState<number | null>(null)
  const [locating, setLocating] = useState(false)
  const [notFound, setNotFound] = useState(false)
  const [resolvedPickup, setResolvedPickup] = useState<string | null>(null)
  const [resolvedDrop, setResolvedDrop] = useState<string | null>(null)

  // Follow light/dark theme toggle on <html>.
  useEffect(() => {
    const observer = new MutationObserver(() => setDark(isDarkMode()))
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] })
    return () => observer.disconnect()
  }, [])

  // Initialise Leaflet map once.
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return
    const map = L.map(containerRef.current, {
      zoomControl: false,
      attributionControl: true,
      scrollWheelZoom: false,
    }).setView(INDIA_CENTER, 4)
    L.tileLayer(OSM_TILES, {
      attribution: ATTRIBUTION,
      maxZoom: 19,
    }).addTo(map)
    const group = L.layerGroup().addTo(map)
    mapRef.current = map
    layerRef.current = group

    const raf = requestAnimationFrame(() => map.invalidateSize())
    return () => {
      cancelAnimationFrame(raf)
      map.remove()
      mapRef.current = null
      layerRef.current = null
    }
  }, [])

  // Apply subtle dark-mode filter directly on OpenStreetMap tiles (no API key needed).
  useEffect(() => {
    const pane = mapRef.current?.getPane('tilePane')
    if (!pane) return
    pane.style.filter = dark ? 'invert(1) hue-rotate(180deg) brightness(0.92) contrast(0.9)' : ''
  }, [dark])

  // Dynamically geocode pickup/drop via Nominatim and draw real OSRM road route.
  useEffect(() => {
    const map = mapRef.current
    const group = layerRef.current
    if (!map || !group) return

    const ac = new AbortController()
    let cabTimer: number | null = null
    const accent = brandColor()
    const dropColor = dark ? '#f4f4f5' : '#18181b'

    const hasPickup = Boolean(pickup)
    const hasDrop = Boolean(drop)

    group.clearLayers()
    setRouteKm(null)
    setNotFound(false)
    setResolvedPickup(null)
    setResolvedDrop(null)

    // Case 1: Nothing selected yet — show clean neutral India view.
    if (!hasPickup && !hasDrop) {
      setLocating(false)
      map.setView(INDIA_CENTER, 4, { animate: false })
      return
    }

    // Case 2: Only pickup OR only drop selected — dynamically geocode and center on it.
    if (!hasPickup || !hasDrop) {
      const placeName = (hasPickup ? pickup : drop)!
      setLocating(true)
      const timeout = window.setTimeout(() => ac.abort(), 9000)
      void geocodePlace(placeName, ac.signal).then((pt) => {
        window.clearTimeout(timeout)
        if (ac.signal.aborted) return
        setLocating(false)
        if (!pt.found) {
          setNotFound(true)
          map.setView(INDIA_CENTER, 4, { animate: false })
          return
        }
        const ll: [number, number] = [pt.lat, pt.lng]
        const color = hasPickup ? accent : dropColor
        const shape = hasPickup ? 'circle' : 'square'
        const role = hasPickup ? 'Pickup' : 'Drop'
        if (hasPickup) setResolvedPickup(pt.label)
        else setResolvedDrop(pt.label)
        L.marker(ll, { icon: dotIcon(color, shape, 16), zIndexOffset: 300 })
          .bindTooltip(`${role}: ${pt.label}`, { permanent: true, direction: 'top', offset: [0, -10] })
          .addTo(group)
        map.setView(ll, 12, { animate: false })
      })
      return () => {
        window.clearTimeout(timeout)
        ac.abort()
      }
    }

    // Case 3: Both pickup & drop known — geocode both dynamically, then fetch real OSRM road route.
    const drawRoute = (from: GeoPoint, to: GeoPoint, coords: [number, number][], dashed: boolean) => {
      group.clearLayers()
      const start: [number, number] = [from.lat, from.lng]
      const end: [number, number] = [to.lat, to.lng]

      const line = L.polyline(coords, {
        color: accent,
        weight: 4,
        opacity: dashed ? 0.65 : 0.9,
        dashArray: dashed ? '6 8' : undefined,
        lineCap: 'round',
        lineJoin: 'round',
      }).addTo(group)

      L.marker(start, { icon: dotIcon(accent, 'circle') })
        .bindTooltip(`Pickup: ${from.label}`, { direction: 'top', offset: [0, -8] })
        .addTo(group)
      L.marker(end, { icon: dotIcon(dropColor, 'square') })
        .bindTooltip(`Drop: ${to.label}`, { direction: 'top', offset: [0, -8] })
        .addTo(group)

      const bounds = line.getBounds()
      if (bounds.isValid()) {
        map.fitBounds(bounds, {
          paddingTopLeft: [36, 52],
          paddingBottomRight: [36, 28],
          maxZoom: 14,
          animate: false,
        })
      }

      if (trackingStage && coords.length >= 2) {
        const startIdx = trackingStage === 'arrived' ? 0 : trackingStage === 'completed' ? coords.length - 1 : 0
        const marker = L.marker(coords[startIdx], { icon: cabIcon(accent), zIndexOffset: 500 }).addTo(group)
        if (trackingStage !== 'completed' && trackingStage !== 'cancelled') {
          let progress =
            trackingStage === 'driver_arriving'
              ? 0.15
              : trackingStage === 'in_progress' || trackingStage === 'on_trip'
                ? 0.35
                : 0
          const limit = trackingStage === 'driver_assigned' || trackingStage === 'driver_arriving' ? 0.25 : 1
          cabTimer = window.setInterval(() => {
            progress += 0.008
            if (progress > limit) progress = trackingStage === 'driver_assigned' ? 0 : 0.25
            const exactIdx = Math.min(coords.length - 1, progress * (coords.length - 1))
            const idx = Math.floor(exactIdx)
            const nextIdx = Math.min(coords.length - 1, idx + 1)
            const t = exactIdx - idx
            const lat = coords[idx][0] + (coords[nextIdx][0] - coords[idx][0]) * t
            const lng = coords[idx][1] + (coords[nextIdx][1] - coords[idx][1]) * t
            marker.setLatLng([lat, lng])
          }, 120)
        }
      }
    }

    setLocating(true)
    const timeout = window.setTimeout(() => ac.abort(), 10000)
    void Promise.all([geocodePlace(pickup!, ac.signal), geocodePlace(drop!, ac.signal)]).then(
      async ([from, to]) => {
        if (ac.signal.aborted) return
        setLocating(false)
        if (!from.found || !to.found) {
          setNotFound(true)
          if (from.found) setResolvedPickup(from.label)
          if (to.found) setResolvedDrop(to.label)
          const known = from.found ? from : to.found ? to : null
          if (known) {
            const role = from.found ? 'Pickup' : 'Drop'
            L.marker([known.lat, known.lng], {
              icon: dotIcon(from.found ? accent : dropColor, from.found ? 'circle' : 'square', 16),
            })
              .bindTooltip(`${role}: ${known.label}`, { permanent: true, direction: 'top', offset: [0, -10] })
              .addTo(group)
            map.setView([known.lat, known.lng], 12, { animate: false })
          } else {
            map.setView(INDIA_CENTER, 4, { animate: false })
          }
          return
        }

        setResolvedPickup(from.label)
        setResolvedDrop(to.label)
        const approxKm = Math.round(Math.max(1, haversineKm(from, to) * 1.2) * 10) / 10
        setRouteKm(approxKm)
        drawRoute(from, to, [[from.lat, from.lng], [to.lat, to.lng]], true)

        const osrm = await fetchOsrmRoute([from.lat, from.lng], [to.lat, to.lng], ac.signal)
        window.clearTimeout(timeout)
        if (ac.signal.aborted || !osrm) return
        setRouteKm(osrm.distanceKm)
        drawRoute(from, to, osrm.coords, false)
      },
    )

    return () => {
      window.clearTimeout(timeout)
      if (cabTimer !== null) window.clearInterval(cabTimer)
      ac.abort()
    }
  }, [pickup, drop, trackingStage, dark])

  const shownPickup = resolvedPickup ?? pickup
  const shownDrop = resolvedDrop ?? drop
  const label =
    shownPickup && shownDrop
      ? `${shownPickup} → ${shownDrop}`
      : shownPickup
        ? `Pickup: ${shownPickup} · Select drop`
        : shownDrop
          ? `Drop: ${shownDrop} · Select pickup`
          : 'Enter pickup location'

  return (
    <div
      className={cn('bg-muted relative h-44 w-full overflow-hidden rounded-xl border sm:h-52', className)}
      aria-label={label}
    >
      <div ref={containerRef} className="z-0 h-full w-full" />
      <div className="bg-background/90 text-foreground pointer-events-none absolute top-2.5 left-2.5 z-[400] flex items-center gap-2 rounded-full border px-2.5 py-1 text-xs font-medium shadow-xs backdrop-blur-xs">
        <span className="size-2 rounded-full bg-(--brand)" aria-hidden="true" />
        <span className="max-w-[16rem] truncate">{label}</span>
        {locating ? (
          <span className="text-muted-foreground">· Locating…</span>
        ) : notFound ? (
          <span className="text-muted-foreground">· Location not found</span>
        ) : routeKm ? (
          <span className="text-muted-foreground tabular-nums">· {routeKm} km</span>
        ) : null}
        {etaLabel ? <span className="text-(--brand) tabular-nums">· {etaLabel}</span> : null}
      </div>
    </div>
  )
}
