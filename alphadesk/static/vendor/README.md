# Vendored front-end libraries (WP 8C)

Saved once from their official CDNs so every page works without the internet (TEAM_NOTES R1, R24).
Templates load them with `url_for('static', filename='vendor/...')`. No CDN fallback: Flask serves these
files itself, so if the page loads, they load too. Don't edit them; to upgrade, download the new exact
version, rename the file with its version and change the `<script>` tags.

| File | Library · version | Source URL (downloaded 6 Dec 2026) | Licence | SHA-256 |
|---|---|---|---|---|
| `tailwindcss-3.4.17.js` | Tailwind CSS Play CDN script 3.4.17 | https://cdn.tailwindcss.com/3.4.17 (what `https://cdn.tailwindcss.com` redirected to) | MIT, `licenses/tailwindcss-LICENSE.txt` (from https://unpkg.com/tailwindcss@3.4.17/LICENSE) | `176e894661aa9cdc9a5cba6c720044cbbf7b8bd80d1c9a142a7c24b1b6c50d15` |
| `htmx-2.0.4.min.js` | htmx 2.0.4 | https://unpkg.com/htmx.org@2.0.4/dist/htmx.min.js | 0BSD (Zero-Clause BSD), `licenses/htmx-LICENSE.txt` | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |
| `cytoscape-3.30.2.min.js` | Cytoscape.js 3.30.2 | https://unpkg.com/cytoscape@3.30.2/dist/cytoscape.min.js | MIT, `licenses/cytoscape-LICENSE.txt` | `83e8c54a6bec655bfd81df07df605649c268af69aeca67a5ea2da54ea42dac81` |

Notes
- The Tailwind Play script builds the CSS in the browser from the classes on the page (no build step, as
  before). It prints a "should not be used in production" warning in the console; that's expected.
- No Cytoscape plug-ins are used (7D's `../workflow_live.js` uses only the core library).
- Fonts are the system font stack (Tailwind's default), so nothing else is downloaded.
