# QuADMESH C++ port (MVP)

A C++17 port of the QuADMESH `tri2quad` pipeline. The Python package in `src/quadmesh/` stays the maintained implementation and the oracle. The port is behind it: the layer sweep gives the same elements as Python with `convex_quads=False`, but the convexity re-cut and the present post-processing are missing. `PORTING_NOTES.md` lists what is ported, what is not and the known differences. This directory is excluded from the wheel and the sdist.

## Build

Requirements: CMake 3.16 or newer and a C++17 compiler (Apple Clang or GCC). Eigen 3.4.0 and Catch2 v3.5.4 are vendored in `third_party/`, so the build makes no network requests.

```bash
cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
cmake --build cpp/build -j
ctest --test-dir cpp/build --output-on-failure
```

The build compiles with `-ffp-contract=off` and without fast-math, so floating-point results match the Python oracle.

## Run

```bash
cpp/build/quadmesh input.14 -o output.14
```

The options mirror `python -m quadmesh.cli`. `--polygon` is not supported. On failure the command prints one error line on stderr, leaves no output file and exits non-zero: 1 bad arguments, 2 missing input, 3 malformed `.14`, 4 conversion failure, 5 write failure.

## Compare with the Python oracle

```bash
python tests/python_oracle/oracle.py compare cpp/build --rand 200
```

This needs a Python environment with `quadmesh` installed. `ctest` compares the port with the output stored in `tests/python_oracle/cases/` and needs no Python. `PORTING_NOTES.md` has the details and maps Python and CHILmesh names to their C++ equivalents.
