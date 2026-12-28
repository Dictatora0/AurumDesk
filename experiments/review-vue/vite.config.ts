import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  build: {
    lib: {
      entry: 'main.ts',
      name: 'ReviewPilot',
      formats: ['iife'],
      fileName: () => 'report.js'
    },
    target: 'es2022',
    minify: 'esbuild'
  },
  define: { 'process.env.NODE_ENV': JSON.stringify('production') }
})
