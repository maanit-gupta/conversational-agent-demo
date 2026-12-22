import { useState } from 'react'

export type Theme = 'light' | 'dark'

const KEY = 'theme'

// Storage can throw (private windows, blocked cookies); the theme then lasts for the page only.
function savedTheme(): Theme {
  try {
    return localStorage.getItem(KEY) === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

function apply(theme: Theme) {
  document.documentElement.classList.toggle('dark', theme === 'dark')
  document.documentElement.style.colorScheme = theme
}

/** Call before the first render, so a dark page never flashes light. */
export function initTheme() {
  apply(savedTheme())
}

export function useTheme() {
  const [theme, setThemeState] = useState<Theme>(savedTheme)
  const setTheme = (next: Theme) => {
    setThemeState(next)
    apply(next)
    try {
      localStorage.setItem(KEY, next)
    } catch {
      // Not remembered; still applied.
    }
  }
  return [theme, setTheme] as const
}
