/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        paper: {
          DEFAULT: '#FAF9F6',
          deep: '#F3F1EA',
          card: '#FFFFFF',
        },
        hairline: {
          DEFAULT: '#E2E0D8',
          strong: '#CFCCC1',
        },
        ink: {
          DEFAULT: '#0F172A',
          soft: '#1E293B',
          muted: '#475569',
          faint: '#64748B',
        },
        teal: {
          DEFAULT: '#008080',
          hover: '#006666',
          tint: '#E6F3F3',
          line: '#9FCFCF',
        },
        gold: {
          DEFAULT: '#B45309',
          tint: '#FEF3C7',
          line: '#F3D48A',
        },
        cherry: {
          DEFAULT: '#DC2626',
          deep: '#B91C1C',
          tint: '#FEF2F2',
          line: '#FCA5A5',
        },
      },
      fontFamily: {
        sans: ['Inter', '"Plus Jakarta Sans"', 'ui-sans-serif', 'system-ui', 'Segoe UI', 'Roboto', 'sans-serif'],
        display: ['"Source Serif 4"', 'Georgia', 'Cambria', '"Times New Roman"', 'serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'monospace'],
        hindi: ['"Noto Sans Devanagari"', 'Inter', 'Mangal', 'sans-serif'],
      },
      boxShadow: {
        card: '0 1px 2px rgba(15, 23, 42, 0.04), 0 1px 1px rgba(15, 23, 42, 0.03)',
        lift: '0 10px 30px -12px rgba(15, 23, 42, 0.18), 0 2px 6px rgba(15, 23, 42, 0.05)',
        focus: '0 0 0 3px rgba(0, 128, 128, 0.25)',
      },
      keyframes: {
        'dash-flow': {
          to: { strokeDashoffset: '-24' },
        },
        'pulse-ring': {
          '0%': { transform: 'scale(0.9)', opacity: '0.7' },
          '100%': { transform: 'scale(1.8)', opacity: '0' },
        },
        shimmer: {
          '0%': { backgroundPosition: '-400px 0' },
          '100%': { backgroundPosition: '400px 0' },
        },
        'toast-in': {
          '0%': { transform: 'translateY(8px)', opacity: '0' },
          '100%': { transform: 'translateY(0)', opacity: '1' },
        },
        'fade-in': {
          '0%': { opacity: '0' },
          '100%': { opacity: '1' },
        },
        'callout-in': {
          '0%': { transform: 'translateY(4px) scale(0.98)', opacity: '0' },
          '100%': { transform: 'translateY(0) scale(1)', opacity: '1' },
        },
      },
      animation: {
        'dash-flow': 'dash-flow 1.1s linear infinite',
        'pulse-ring': 'pulse-ring 1.6s cubic-bezier(0.2, 0.6, 0.4, 1) infinite',
        shimmer: 'shimmer 1.4s linear infinite',
        'toast-in': 'toast-in 180ms ease-out',
        'fade-in': 'fade-in 160ms ease-out',
        'callout-in': 'callout-in 320ms ease-out both',
      },
    },
  },
  plugins: [],
};
