// The one place for the brand: name, logo text, mark and accent colour. Change it here, run
// `npm run build`, and the page title, tab icon, logo, buttons, orb and focus rings follow.

interface Accent {
  /** Buttons, the orb, rings and accented words. Needs 4.5:1 on the page and card backgrounds. */
  color: string
  hover: string
  /** Text on `color` and on `hover`, 4.5:1 on both. */
  on: string
}

export const BRAND: { name: string; logoText: string; mark: string; accent: { light: Accent; dark: Accent } } = {
  name: 'Conversational Agent',
  logoText: 'Conversational Agent',
  /** SVG path in a 24 × 24 box, drawn as a 2-wide stroke. */
  mark: 'M4 10v4M8 7v10M12 4v16M16 8v8M20 10v4',
  accent: {
    light: { color: '#0f766e', hover: '#115e59', on: '#ffffff' },
    dark: { color: '#2dd4bf', hover: '#5eead4', on: '#042f2e' },
  },
}

const variables = ({ color, hover, on }: Accent) =>
  `--brand:${color};--primary:${color};--primary-hover:${hover};--primary-foreground:${on};--ring:${color};` +
  `--chatcn-accent:${color};--chatcn-primary:${color};--chatcn-primary-hover:${hover};--chatcn-primary-fg:${on}`

/** Doubled selectors, to win over index.css and the styles the voice component adds when it loads. */
export const brandCss = `:root:root{${variables(BRAND.accent.light)}}:root:root.dark{${variables(BRAND.accent.dark)}}`

export const brandIcon =
  'data:image/svg+xml,' +
  encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="6" fill="${BRAND.accent.light.color}"/>` +
      `<path d="${BRAND.mark}" transform="translate(4.8 4.8) scale(.6)" fill="none" stroke="${BRAND.accent.light.on}" stroke-width="2.4" stroke-linecap="round"/></svg>`,
  )
