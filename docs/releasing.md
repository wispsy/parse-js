# Release qualification

Use Evok Build as the declared backend. Both the wheel and source archive
are pure Python. The package includes `py.typed` and the Unicode data notice.

```sh
evok build --backend declared --dist dist .
python scripts/qualify.py dist --tag v0.1.0 --receipt release-artifacts.json
```

The qualification script installs each distribution into a fresh
environment outside the checkout and runs the same test suite against the
installed package. The release workflow checks that the selected version
tag matches the package version, verifies artifacts and uploads the
qualified files through the `pypi` GitHub environment with OIDC.

Register `wispsy/parse-js`, `release.yaml` and environment `pypi` as a
pending Trusted Publisher for `parse-js` before the first upload. Dispatch **Release package** on the version tag;
leave `publish` false to qualify without uploading. GitHub release creation
and tag pushes no longer launch hosted jobs. Astree's JavaScript extra resolves `parse-js` through the
package index, so publish the parser before publishing Astree 0.2.0.
For local Astree qualification before publication, point `UV_FIND_LINKS`
at the directory containing the verified parser wheel.

Run **CI 🍑** from GitHub Actions or start and play its manual GitLab branch job.
