import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource/plus-jakarta-sans/400.css'
import '@fontsource/plus-jakarta-sans/500.css'
import '@fontsource/plus-jakarta-sans/600.css'
import '@fontsource/plus-jakarta-sans/700.css'
import '@fontsource/jetbrains-mono/400.css'
import '@fontsource/jetbrains-mono/400-italic.css'
import '@fontsource/jetbrains-mono/500.css'
import '@fontsource/jetbrains-mono/600.css'
import '@fontsource/jetbrains-mono/700.css'
import '@fontsource/instrument-serif/400.css'
import '@fontsource/instrument-serif/400-italic.css'
import './index.css'
import App from './App.tsx'
import { getNativeBridge, installGlobalWebViewInterceptors } from './lib/nativeBridge.ts'

// Initialize retro-vintage dual theme (default to light mode)
const urlParams = typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null
const queryTheme = urlParams ? urlParams.get('theme') : null
const savedTheme = queryTheme || (typeof window !== 'undefined' ? localStorage.getItem('monika_theme') : null)
const initialTheme = savedTheme === 'dark' ? 'dark' : 'light'
document.documentElement.setAttribute('data-theme', initialTheme)
if (queryTheme && typeof window !== 'undefined') {
  localStorage.setItem('monika_theme', queryTheme)
}
if (typeof window !== 'undefined') {
  installGlobalWebViewInterceptors(getNativeBridge())
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
