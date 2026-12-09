# Linux natural-language search: production release

The public site is published from `production` by `content-deploy.yml` through
the existing Akamai NetStorage upload. The `main` branch's CloudFront preview is
a separate deployment. Merging this release PR into `production` triggers the
public publishing workflow; creating the PR does not deploy it.

## What is promoted

The existing browser search implementation uses the production KB
`https://knowledge.armdevtechapi.com/search`. It sends the user's query with
`doc_type=Ecosystem Dashboard` and `platform=linux`. The KB preserves the
dashboard document-type alias; `edition` is no longer sent. The browser accepts
new tag arrays and legacy scalar metadata during the KB rollout.
Returned package URLs are matched to rows already rendered in the page. Where
editions share a URL, a legacy edition field or an exact catalog-derived KB title
must identify the row; ambiguous hits are omitted with a notice. KB ranking is
retained; catalog license, category and recorded-test filters narrow the first
50 KB hits and can miss matches below that cutoff.
There is no additional language model or hosted search API in this release.

The shared search UI includes the approved title and subtitle from PR #1146:

- **Title:** Find software packages that run on Linux on Arm
- **Subtitle:** Enter a package name or describe the software you need, such as
  “a database for vector search.”

The Linux feature is selected by `config.browser.production.toml`; Windows
retains its package-name search. The feature still carries its Preview label.

## Validate before merging

1. The KB owner must enable direct browser access from
   `https://developer.arm.com` on the production KB and confirm the expected
   public request load. The origin has no `/ecosystem-dashboard` path suffix.
2. Confirm that the public site's Content Security Policy permits the KB origin
   in `connect-src`, including any policy applied by the delivery platform.
3. Review the production build and browser acceptance: representative queries,
   real package matching, filters, empty results, labelled package-name fallback,
   mobile layout and response times. CI uses controlled evidence; it does not
   establish this live-browser acceptance.
4. Merge through the existing production review process. The publishing job
   runs a bounded HTTP/JSON/CORS check before building and before loading the
   NetStorage SSH key. This check cannot replace a browser CSP check.

Local checks, using the production workflow's Hugo 0.130.0:

```sh
node --test poc/tests/ui_search.test.cjs
python3 -m unittest discover -s .github/scripts/tests -p 'test_*browser*search*.py' -v
HUGO_PRODUCTION=true hugo --minify --config config.toml,config.browser.production.toml
python3 .github/scripts/check_browser_search_release.py
```

The last command makes one credential-free production KB request. A missing
origin allowance, redirect or invalid response must fail the release check.
The API client's failure path remains labelled package-name matching; it must
not be presented as a successful semantic search.

## Rollback

Set `conversational_search_enabled = false` in the production overlay through a
reviewed change and publish through the same workflow. The KB preflight then
skips, and the build restores the existing package-name search. Reverting the
release PR also restores the previous build command. Retain the current runner,
Hugo pins and NetStorage SSH configuration during either rollback.
