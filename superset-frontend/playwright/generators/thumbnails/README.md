<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# Viz picker thumbnail capture

`capture-viz-thumbnails.spec.ts` renders the example charts on a running
Superset and writes the screenshots over the images the viz picker shows: each
plugin's `thumbnail` / `thumbnailDark` and its `exampleGallery` images. It's a
generator, not a test. CI never runs it, and it skips itself unless
`CAPTURE_THUMBNAILS` is set (the npm script sets it).

## What it does

1. Lists every chart on every dashboard through the API, grouped by viz type.
2. Reads where each viz type's images live from the plugin source
   (`vizTypeImages.ts`): it follows `MainPreset` to each plugin class and reads
   the `thumbnail`, `thumbnailDark` and `exampleGallery` entries of its
   metadata. Nothing is hard-coded, so new plugins and renamed images are
   picked up as they are.
3. For each viz type, the first chart (alphabetically, unless overridden)
   becomes the 512×512 thumbnail, and each further chart fills the next
   800×460 gallery slot. Images keep their file type: `.png` paths get a PNG,
   `.jpg` paths a JPEG.
4. Dark images are rendered with `prefers-color-scheme: dark` and written only
   where the plugin declares a dark variant. If the dark render comes out
   identical to the light one (the theme isn't following the system scheme),
   the dark file is left alone.

At the end it lists viz types with no example chart on any dashboard and
gallery slots it left alone for lack of another distinct chart. Add example
charts (`superset/examples/`) to fill those.

## Running it

You need a running Superset with the examples loaded (`superset
load-examples`) and an admin login, plus Playwright's Chromium
(`npx playwright install chromium`). Then, from `superset-frontend/`:

```bash
# all viz types
PLAYWRIGHT_BASE_URL=http://localhost:8088 npm run thumbnails:capture

# only some viz types
VIZ_TYPES=rose,bullet npm run thumbnails:capture

# pick which chart becomes a viz type's thumbnail
PREFERRED_SLICES="pie=Product Line Donut;rose=Population Nightingale Rose" \
  npm run thumbnails:capture
```

Log in details come from `PLAYWRIGHT_ADMIN_USERNAME` / `PLAYWRIGHT_ADMIN_PASSWORD`
(default `admin` / `general`), as for the other Playwright suites.

Dark captures need the instance to follow the system color scheme, for example
with `THEME_DARK` set in `superset_config.py`.

## Before committing images

- It overwrites files in place. Review the diff and keep only the images that
  got better; a chart that errored or rendered empty makes a bad thumbnail.
- Compress what you keep. Screenshots come out larger than they need to be:
  `oxipng -o 4 --strip safe <png files>` and `jpegoptim --strip-all -m85 <jpg
  files>` (or any equivalent) usually halve them.
- Split large refreshes into several PRs, by plugin family, so each one can be
  reviewed.
