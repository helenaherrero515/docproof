import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// Relative base, so the build works from any path (GitHub Pages, a file server, a subfolder).
export default defineConfig({
  base: './',
  plugins: [react(), tailwindcss()],
});
