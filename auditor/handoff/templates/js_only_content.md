<!-- full: server-render or pre-render steps -->
## Confirm
```bash
$curl_lines
```
$pages

## Fix
Make the server send the main text in the HTML, before any JavaScript runs:

1. **Server-side rendering or static generation** in the framework the site uses: Next.js (`getServerSideProps` / server components, or static export), Nuxt (`ssr: true`), SvelteKit and Remix render on the server by default; Angular has Angular SSR; for Vue or React single-page apps, move the pages to one of these.
2. **If that is not possible soon, pre-render** these routes at build time (for example with a prerender plugin for the bundler) or serve a pre-rendered snapshot to crawlers.
3. Keep the text in the HTML itself: headings, product names, prices, descriptions and FAQ answers must not be fetched later by a script.

Check the result with JavaScript turned off in the browser: the main text should still be there.
