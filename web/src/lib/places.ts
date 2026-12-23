// Dynamic global geocoding via free OpenStreetMap Nominatim (cached in memory
// and sessionStorage). No static place list, alias matching, or country lock.

export interface GeoPoint {
  lat: number
  lng: number
  label: string
  found: boolean
}

const DEFAULT_CENTER: GeoPoint = { lat: 22.5937, lng: 78.9629, label: 'India', found: false }
const CACHE_PREFIX = 'geo_v3:'
const memoryCache = new Map<string, GeoPoint>()

function normalize(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/^the\s+/, '')
    .replace(/\s+(?:too|also|please|pls|bro|yaar)$/, '')
    .replace(/\s+/g, ' ')
}

function readCache(key: string): GeoPoint | null {
  const mem = memoryCache.get(key)
  if (mem) return mem
  try {
    const raw = sessionStorage.getItem(CACHE_PREFIX + key)
    if (!raw) return null
    const parsed = JSON.parse(raw) as GeoPoint
    if (typeof parsed.lat === 'number' && typeof parsed.lng === 'number') {
      memoryCache.set(key, parsed)
      return parsed
    }
  } catch {
    // ignore storage errors
  }
  return null
}

function writeCache(key: string, point: GeoPoint): void {
  memoryCache.set(key, point)
  try {
    sessionStorage.setItem(CACHE_PREFIX + key, JSON.stringify(point))
  } catch {
    // ignore storage errors
  }
}

export function getCachedPlace(raw: string): GeoPoint | null {
  const key = normalize(raw)
  return key ? readCache(key) : null
}

function formatDisplayName(displayName: string | undefined, fallback: string): string {
  if (!displayName) return fallback
  const parts = displayName
    .split(',')
    .map((p) => p.trim())
    .filter(Boolean)
  if (!parts.length) return fallback
  if (parts.length === 1) return parts[0]
  const first = parts[0]
  const second = parts[1]
  // Avoid redundant "Chandigarh, Chandigarh"
  if (first.toLowerCase() === second.toLowerCase()) return first
  // Keep it compact and readable (e.g. "Indira Gandhi International Airport, New Delhi").
  const combined = `${first}, ${second}`
  return combined.length <= 58 ? combined : first
}

async function geocodePhoton(query: string, signal?: AbortSignal): Promise<GeoPoint | null> {
  try {
    // Free Photon API (by Komoot) has built-in Elasticsearch fuzzy matching for typos.
    const url = `https://photon.komoot.io/api/?q=${encodeURIComponent(query)}&limit=1`
    const res = await fetch(url, { signal, headers: { Accept: 'application/json' } })
    if (!res.ok) return null
    const data = (await res.json()) as {
      features?: {
        geometry?: { coordinates?: [number, number] }
        properties?: { name?: string; city?: string; state?: string; country?: string }
      }[]
    }
    const feat = data.features?.[0]
    const coords = feat?.geometry?.coordinates
    if (!coords || coords.length < 2) return null
    const [lng, lat] = coords
    if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null
    const p = feat?.properties ?? {}
    const parts = [p.name, p.city || p.state].filter(Boolean) as string[]
    const label = parts.length ? parts.join(', ') : query
    return { lat, lng, label: label.length <= 58 ? label : (parts[0] ?? query), found: true }
  } catch {
    return null
  }
}

/** Dynamically resolve any location via Nominatim, with free Photon fuzzy fallback for typos. */
export async function geocodePlace(raw: string, signal?: AbortSignal): Promise<GeoPoint> {
  const clean = raw.trim()
  const key = normalize(clean)
  if (!key) return DEFAULT_CENTER

  const cached = readCache(key)
  if (cached) return cached

  try {
    const url = `https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&q=${encodeURIComponent(clean)}`
    const res = await fetch(url, {
      signal,
      headers: { Accept: 'application/json' },
    })
    if (res.ok) {
      const data = (await res.json()) as { lat: string; lon: string; display_name?: string }[]
      const hit = data[0]
      if (hit) {
        const lat = Number.parseFloat(hit.lat)
        const lng = Number.parseFloat(hit.lon)
        if (Number.isFinite(lat) && Number.isFinite(lng)) {
          const point: GeoPoint = {
            lat,
            lng,
            label: formatDisplayName(hit.display_name, clean),
            found: true,
          }
          writeCache(key, point)
          return point
        }
      }
    }
  } catch {
    // Fall through to Photon fuzzy geocoder.
  }

  // Fallback to free Photon fuzzy search (handles typos like "chndigarh airpoty").
  const fuzzy = await geocodePhoton(clean, signal)
  if (fuzzy) {
    writeCache(key, fuzzy)
    return fuzzy
  }

  return { ...DEFAULT_CENTER, label: clean }
}

export function haversineKm(a: GeoPoint, b: GeoPoint): number {
  const toRad = (deg: number) => (deg * Math.PI) / 180
  const R = 6371
  const dLat = toRad(b.lat - a.lat)
  const dLng = toRad(b.lng - a.lng)
  const s =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLng / 2) ** 2
  return 2 * R * Math.atan2(Math.sqrt(s), Math.sqrt(1 - s))
}
