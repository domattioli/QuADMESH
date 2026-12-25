# Test mesh fixtures

The `.14` test meshes are not stored in this repository. `tests/conftest.py` puts them into the gitignored folder `tests/fixtures/meshes/`. To do that without running the tests:

```bash
python scripts/fetch_fixtures.py
```

With `VALENCE_TOKEN` set, the meshes come from the Valence registry through `chilmesh.registry`. The registry hash and the downloaded bytes must both match the pinned SHA-256. A 401, a 404, a malformed reply or a mismatch fails. A 429, a 503 or a transport outage skips.

Without `VALENCE_TOKEN`, or when `chilmesh.registry` is not available, the meshes bundled in `chilmesh.data` are used if their bytes match the pin. Tests that need any other mesh skip and print the reason. Fork pull requests receive no `VALENCE_TOKEN`, so skips are expected there.

Set `QUADMESH_NO_FETCH=1` to skip the network even when a token is set. The bundled meshes are still used.

`Mixed_Test.14` is no longer in the Valence registry, so the tests that need it always skip.

Do not put `VALENCE_TOKEN` in a shell command. Load it from a local `.env`; agents use the `use-env-secret` skill for that.
