/** @type {import('tailwindcss').Config} */
/* ============================================================================
   ALIS DESIGN — design tokens (the single source of design truth).
   Tune these by eye; every component consumes them.

   Direction: "a monograph that happens to be software." A DARK
   gallery matched to alis.com — TRUE BLACK base, layered near-black
   surfaces, white light-weight type, lots of air. Work/imagery pops on black.
   (Body base #000 is set in index.css.)
   ========================================================================== */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}', '!./src/admin/**'],
  theme: {
    extend: {
      colors: {
        // ── Grounds: true black base (#000 in index.css) + lifted near-black
        //    surface tiers so the dark UI has depth (never flat-black-on-black).
        paper: '#111111',         // elevated surfaces: cards / composer / modal
        'paper-2': '#1a1a1a',     // sidebar / message panels (site footer tone)
        surface: '#242424',       // raised / hover
        'surface-2': '#2e2e2e',   // pressed
        // ── Ink: white → muted grays, all ≥4.5:1 on the black base ───────────
        ink: '#f5f5f5',           // primary near-white text
        'ink-2': '#b3b3b3',       // secondary (~10:1 on #000)
        'ink-3': '#8c8c8c',       // muted / metadata / placeholder (~6:1 on #000)
        // ── Lines: subtle light-on-dark hairlines (low-lightness grays) ──────
        line: '#2a2a2a',
        'line-soft': '#1f1f1f',
        'line-strong': '#3a3a3a',
        // ── The ONE whisper accent — warm light stone, reads on dark. ───────
        accent: '#b8b1a4',
        'accent-soft': '#8a8275',
      },
      fontFamily: {
        sans: ['"Helvetica Neue"', 'Inter', 'system-ui', '-apple-system', 'Segoe UI', 'Arial', 'sans-serif'],
        mono: ['"SF Mono"', 'ui-monospace', 'Menlo', 'monospace'],
      },
      // ── Type scale: display / heading / body / caption ────────────────────
      fontSize: {
        display: ['clamp(1.9rem, 1.4rem + 2vw, 2.9rem)', { lineHeight: '1.08', letterSpacing: '-0.012em', fontWeight: '300' }],
        h1: ['1.55rem', { lineHeight: '1.2', letterSpacing: '-0.01em', fontWeight: '400' }],
        h2: ['1.15rem', { lineHeight: '1.3', letterSpacing: '-0.005em', fontWeight: '400' }],
        body: ['0.975rem', { lineHeight: '1.7' }],
        'body-lg': ['1.08rem', { lineHeight: '1.75' }],
        caption: ['0.78rem', { lineHeight: '1.5' }],
        micro: ['0.66rem', { lineHeight: '1.4' }],
      },
      letterSpacing: {
        wordmark: '0.34em',   // the signature wide tracking
        wide2: '0.2em',       // small-caps labels
        wide1: '0.09em',
      },
      // ── Rounding: one coherent radius scale (refined-medium) ──────────────
      // Premium product rounding — present and intentional, never bubbly.
      // Small controls use sm; cards/composer/panels use lg; modals use xl.
      // Tune all corners from here.
      borderRadius: {
        none: '0',
        sm: '6px',        // chips, tabs, small buttons, history rows, inputs
        DEFAULT: '10px',  // buttons, hover surfaces, sidebar affordances
        md: '10px',       // (alias of DEFAULT for intent)
        lg: '16px',       // cards, composer, message panels
        xl: '20px',       // modals / the search window
        full: '9999px',   // pills & dots
      },
      maxWidth: {
        reading: '720px',     // calm reading measure for the conversation
      },
      boxShadow: {
        // Premium = no candy shadows. Hairline-soft lifts only.
        soft: '0 1px 2px rgba(21,18,13,0.04)',
        lift: '0 6px 24px -12px rgba(21,18,13,0.14)',
      },
      // ── Considered motion — slow, eased, never bouncy ─────────────────────
      transitionTimingFunction: {
        glide: 'cubic-bezier(0.22, 1, 0.36, 1)',  // ease-out, settles softly
        soft: 'cubic-bezier(0.4, 0, 0.2, 1)',
      },
      transitionDuration: {
        250: '250ms',
        350: '350ms',
        450: '450ms',
      },
      keyframes: {
        'fade-up': {
          '0%': { opacity: '0', transform: 'translateY(8px)' },
          '100%': { opacity: '1', transform: 'translateY(0)' },
        },
        'fade-in': {
          '0%': { opacity: '0' },
          '100%': { opacity: '1' },
        },
        settle: {
          '0%': { opacity: '0', transform: 'translateY(4px) scale(0.997)' },
          '100%': { opacity: '1', transform: 'translateY(0) scale(1)' },
        },
        // the light/water signature — a very slow daylight drift
        daylight: {
          '0%': { transform: 'translate3d(-3%, -2%, 0) scale(1.05)', opacity: '0.55' },
          '50%': { transform: 'translate3d(3%, 2%, 0) scale(1.12)', opacity: '0.8' },
          '100%': { transform: 'translate3d(-3%, -2%, 0) scale(1.05)', opacity: '0.55' },
        },
        // login completion — the whole app eases into view (fade + soft rise +
        // a near-imperceptible scale-up), so sign-in resolves instead of cutting.
        'app-enter': {
          '0%': { opacity: '0', transform: 'translateY(8px) scale(0.985)' },
          '100%': { opacity: '1', transform: 'translateY(0) scale(1)' },
        },
        // drag overlay — a calm breathing pulse while a file hovers the window.
        'drop-pulse': {
          '0%, 100%': { opacity: '0.85', transform: 'scale(1)' },
          '50%': { opacity: '1', transform: 'scale(1.025)' },
        },
      },
      animation: {
        'fade-up': 'fade-up 0.45s cubic-bezier(0.22,1,0.36,1)',
        'fade-in': 'fade-in 0.5s cubic-bezier(0.22,1,0.36,1)',
        settle: 'settle 0.6s cubic-bezier(0.22,1,0.36,1)',
        daylight: 'daylight 26s ease-in-out infinite',
        'app-enter': 'app-enter 0.55s cubic-bezier(0.22,1,0.36,1)',
        'drop-pulse': 'drop-pulse 2.4s ease-in-out infinite',
      },
    },
  },
  plugins: [],
}
