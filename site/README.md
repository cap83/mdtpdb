# Project site

Static landing page for ModiTopDB, published to GitHub Pages from this folder.

- `index.html` — the single page; English by default, with an EN/RU switch in the
  header (`?lang=ru` selects Russian directly, the choice is kept in
  `localStorage` under `mdtp-lang`).
- `styles.css` — styles; `script.js` — language switch, copy buttons and the
  download section. No build step and no external dependencies.
- The **Download** section (`#download`) always links to
  <https://github.com/cap83/mdtpdb/releases/latest> and, when the GitHub API is
  reachable, fills in the version, release date and direct file links from
  `https://api.github.com/repos/cap83/mdtpdb/releases/latest`. The static
  fallback links every item to the release page. Asset matching patterns live in
  `pickAsset()` in `script.js`; update them if release file names change.
- `assets/` — favicon and the mascot (a copy of `assets/mascot-3.1.webp`).
  If the mascot is replaced in the repository, copy it here as well.
- `404.html` — GitHub Pages 404 page. It uses absolute `/mdtpdb/` paths because
  Pages serves it for arbitrary missing URLs; update them if the site moves to a
  custom domain.
- `robots.txt`, `sitemap.xml`, `sitemap.txt` — search-engine discovery.
  `sitemap.xml` is the primary sitemap; `sitemap.txt` is a plain-text fallback
  (one URL per line). The Pages workflow rewrites the XML `lastmod` to the
  deploy date, so it stays current without manual edits.
- `<key>.txt` (32 hex chars) — IndexNow key for Bing and Yandex;
  <https://www.indexnow.org/documentation>. The file name must match the key,
  and the page is submitted to `https://api.indexnow.org/indexnow` together with
  `keyLocation: https://cap83.github.io/mdtpdb/<key>.txt`.
- Documentation links point to files on `main` in this repository, so the site
  does not duplicate the docs. When renaming a doc file, update the matching
  `href` in `index.html`.

## Local preview

From the repository root:

```bash
python -m http.server 8000 --directory site
```

Then open <http://localhost:8000/>.

## Deployment

`.github/workflows/pages.yml` publishes this folder when `site/**` changes on
`main` (or from **Actions → Deploy project site → Run workflow**). The repository
must have **Settings → Pages → Build and deployment → Source: GitHub Actions**.

Site URL: <https://cap83.github.io/mdtpdb/>.

If the Pages site is not enabled yet, the workflow run ends green with a notice
and skips the deployment; enable Pages and re-run the workflow once.
