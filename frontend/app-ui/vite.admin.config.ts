import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from 'tailwindcss'
import autoprefixer from 'autoprefixer'
// @ts-expect-error: a plain JS config with no declaration file
import base from './tailwind.config.js'

// The console builds apart from the UI, outside its static files, so the BFF's gated route is the only way
// to get it. It carries its own React and its own utility classes.
export default defineConfig({
  plugins: [react()],
  publicDir: false,
  define: { 'process.env.NODE_ENV': '"production"' },
  css: { postcss: { plugins: [tailwindcss({ ...base, content: ['./src/admin/**/*.{ts,tsx}'] }), autoprefixer()] } },
  build: {
    outDir: 'dist-admin',
    emptyOutDir: true,
    lib: { entry: 'src/admin/index.tsx', formats: ['es'], fileName: () => 'console.js' },
  },
})
