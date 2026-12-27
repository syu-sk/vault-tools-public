# Vendored MathJax 3.2.2

- **What:** `tex-svg-full.js`, the MathJax 3.2.2 combined TeX-input / SVG-output component (`es5/tex-svg-full.js`), plus its `LICENSE`.
- **Source:** `npm pack mathjax@3.2.2`, file `package/es5/tex-svg-full.js`.
- **sha256:** `a4354ff94fd868aea0cc6eaaa79a57fda0588646fc46ee3700a349ee0a11cbe6` (2,275,113 bytes).
- **Licence:** Apache-2.0 (see `LICENSE`).
- **Why a sidecar:** the dashboard must make zero network requests, so MathJax has to be local. At 2.3 MB it is not inlined into the hourly-rebuilt `dashboard.html`; the local page loads it lazily through a relative `file://` `<script src="../Sync/Dashboard/vendor/mathjax-3.2.2/tex-svg-full.js">`, and only when the Study tab is first opened. `artifact.html` never references it.
- **Do not edit.** To upgrade, replace the whole folder with the new version and re-verify that the page still makes zero non-`file:` requests. Do not switch to MathJax 4.x without that check.
- `build.py` never writes here (DATA_CONTRACT.md §15).
