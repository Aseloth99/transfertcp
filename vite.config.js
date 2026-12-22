import { defineConfig } from "vite";
import { sveltekit } from "@sveltejs/kit/vite";
import adapter from "@sveltejs/adapter-static";
import { vitePreprocess } from "@sveltejs/vite-plugin-svelte";

// SvelteKit 3 takes its configuration here (svelte.config.js is no longer read); src/lib is imported as #lib/...
// through the "imports" field of package.json. Tauri has no Node.js server, so adapter-static with a fallback to
// index.html puts the site in SPA mode.
export default defineConfig(() => ({
  plugins: [
    sveltekit({
      preprocess: vitePreprocess(),
      adapter: adapter({ fallback: "index.html" }),
    }),
  ],
  clearScreen: false,
  // The dev server (tauri devUrl and the screenshot harness) lives on 39651 and fails instead of wandering to another
  // port.
  server: {
    port: 39651,
    strictPort: true,
    host: "127.0.0.1",
    watch: { ignored: ["**/src-tauri/**", "**/crates/**", "**/target/**"] },
  },
}));
