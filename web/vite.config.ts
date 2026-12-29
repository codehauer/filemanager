import react from '@vitejs/plugin-react';
import {defineConfig} from 'vite';

export default defineConfig({
  plugins: [react()],
  build: {
    // Inside of the Python package, so that the pages are installed together with it.
    outDir: '../src/filemanager/webui',
    emptyOutDir: true,
    chunkSizeWarningLimit: 2000,
  },
  server: {
    proxy: {'/api': 'http://127.0.0.1:8765'},
  },
});
