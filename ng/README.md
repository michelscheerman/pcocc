# pcocc-ng

Python 3 rewrite of pcocc (Private Cloud On a Compute Cluster). This
sub-project coexists with the legacy Python 2.7 tree at the repository
root until feature parity is reached; see the migration plan milestones.

- Target: Python 3.9+ (EL9 system Python), asyncio-first, typed.
- Distribution name `pcocc-ng`, console script `pcocc-ng`; the import
  package stays `pcocc` (always installed in its own venv).

## Development

```bash
cd ng
uv sync                      # creates a 3.9 venv (pinned in .python-version)
uv run pytest                # tests
uv run ruff check src tests  # lint
uv run mypy src              # types
uv run pcocc-ng --help       # the CLI
```

Configuration is read from `/etc/pcocc` (override with
`PCOCC_CONFIG_DIR`) and `~/.pcocc` (override with `PCOCC_USER_CONF_DIR`).

## Status

Implemented so far (milestones M0–M2 of the migration plan):

- `errors`, `context` (replaces the legacy `Config` singleton),
  `util.proc` (CommandRunner seam with `FakeRunner` for tests)
- `kvstore`: KeyStore interface + in-memory implementation with
  revisions, CAS, blocking waits and TTL semantics (etcd v3 client lands
  in M3)
- `config`: Pydantic models and loaders for `networks.yaml`,
  `resources.yaml`, `templates.yaml` (inheritance, placeholders),
  `repos.yaml`, `batch.yaml`
- `images`: content-addressed object store (byte-compatible with legacy
  repositories), image manager (import/export/copy/resize/revisions/GC)
  with qemu-img behind the runner seam
- `cli`: `pcocc-ng template list/show`, `pcocc-ng image
  list/show/repo list` (read-only subset)
