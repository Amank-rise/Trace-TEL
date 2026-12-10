import type { Config } from 'tailwindcss';

const config: Config = {
  // Dark mode controlled by a `.dark` class on <html> — toggled by user preference
  darkMode: 'class',
  content: [
    './index.html',
    './src/**/*.{ts,tsx}',
  ],
  theme: {
    extend: {
      colors: {
        // Forensic brand palette
        brand: {
          50:  '#f0f4ff',
          100: '#dce6fe',
          200: '#b9cdfd',
          300: '#85a9fa',
          400: '#507cf6',
          500: '#2a55ef',
          600: '#1a3fe3',
          700: '#162fcf',
          800: '#1829a8',
          900: '#192784',
          950: '#121851',
        },
        // Status colours for forensic findings
        finding: {
          unverified: '#f59e0b',
          relevant:   '#10b981',
          verify:     '#6366f1',
          irrelevant: '#6b7280',
        },
      },
      fontFamily: {
        sans: [
          '-apple-system',
          'BlinkMacSystemFont',
          '"Segoe UI"',
          'Roboto',
          'sans-serif',
        ],
        mono: [
          '"JetBrains Mono"',
          '"Fira Code"',
          'Consolas',
          'monospace',
        ],
      },
      screens: {
        // Standard breakpoints — mobile-first
        xs: '390px',   // iPhone 14
        sm: '640px',
        md: '768px',
        lg: '1024px',
        xl: '1280px',
        '2xl': '1440px', // Target laptop viewport
      },
    },
  },
  plugins: [],
};

export default config;
