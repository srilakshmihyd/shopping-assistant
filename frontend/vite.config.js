import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  // While developing, send /api requests to the FastAPI backend.
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
})
