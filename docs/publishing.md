# Publishing HEL

GitHub Actions builds the package on pull requests and pushes to main. It checks the source distribution and wheel with Twine, installs the wheel in a new environment, and exercises the CLI and the MCP server over stdio. Those builds cannot publish to PyPI.

## One-time setup

For the initial release, the project owner registers a [pending Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) on PyPI.

| Field | Value |
|---|---|
| Project | `harness-evolution-lab` |
| Owner | `KineticMate` |
| Repository | `harness-evolution-lab` |
| Workflow | `publish.yml` |
| Environment | `pypi` |

The GitHub environment accepts release tags matching `v*`. Only the publishing job has permission to request an OIDC token. It downloads the tested artifacts without checking out or running the project code. No long-lived PyPI token is required.

## Release

1. Update the version in `pyproject.toml`, review the PyPI description in [PYPI.md](PYPI.md) and run the [checks](../AGENTS.md). Wait for the checks and package build on main.
2. Tag the tested commit with `v` followed by the exact project version. Publish a stable GitHub release from that tag. Prereleases and draft releases do not trigger the upload.
3. Check [the publishing job](https://github.com/KineticMate/harness-evolution-lab/actions/workflows/publish.yml) and the [PyPI files](https://pypi.org/project/harness-evolution-lab/#files). Verify the wheel and source hashes against the `python-dist` artifact for that release.
4. In a clean environment install the exact version from PyPI, run `hel demo`, `hel demo tickets`, and create a fresh lab with `hel init`. Install the matching `[mcp]` extra and run `python -I scripts/verify_installed_mcp.py` from the checkout.

If publication failed before uploading any file, fix the publisher configuration and rerun the failed job. A manual dispatch of the same workflow requires a matching release tag. Never move a published tag or reuse a version for changed files.
