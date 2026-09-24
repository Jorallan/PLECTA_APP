# PLECTA App

Depth reconstruction for filament images, run locally in the browser. Give it
2-D filament centrelines and, ideally, the grayscale image they were traced on.
At every projected crossing it decides which filament is on top, imposes one
consistent vertical order, infers the fewest layers that order needs, and gives
each filament a metric height so that no two tubes interpenetrate. It shows the
film in three linked views and exports it.

The physics is [PLECTA](https://github.com/Jorallan/PLECTA)'s, imported rather
than copied: `plecta.depth` for crossings, evidence, ordering and heights,
`plecta.image.measurement` for the width, `plecta.bending` for the bending
option. Each crossing gets a signed evidence score `s`: `sign(s)` says which
filament is on top, `|s|` is the weight the ordering gives it, and `|s| < 0.40`
abstains. The `p` in the export is a monotone relabelling of `s`, not a
probability.

## Run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

.\.venv\Scripts\python.exe run.py                              # http://127.0.0.1:8770
.\.venv\Scripts\python.exe run.py --scene "C:\path\to\scene"   # headless: print the report
.\.venv\Scripts\python.exe -m pytest -q                        # 122 tests, ~25 s
```

`Start PLECTA App.bat` finds a Python and starts the same thing. If that Python
lacks numpy, scipy or Pillow, or has a broken LAPACK, `run.py` finds one that
works (this folder's `.venv` first) and relaunches there. PLECTA is found as an
installed package, through `PLECTA_SOURCE`, or as a checkout beside this one
named `PLECTA`, `plecta` or `stubmatch`. Without pytest,
`python -m unittest discover -s tests -t .` runs the same suite.

## Input

Point **Instances** at one of these (`File…` and `Folder…` open a native
dialog):

| input | what happens |
|---|---|
| `*_centerlines.json` | annotated polylines and widths, used as they are |
| multilabel `.npz` | one page per instance, each thinned to a centreline |
| label image (integer TIFF/PNG) | one page per label value |
| multi-page TIFF | one page per frame |
| binary mask | grouped into instances by PLECTA (needs the optional extras in `requirements.txt`), then thinned |
| a folder | searched for one of the above |

The grayscale is found beside the input, or set under **Grayscale image**; one
of the wrong size is refused. The default radius and all over/under evidence
come from it. Without it, pick another radius source; every crossing then
abstains and the vertical order is a tie-break, not a measurement.

## The knobs that matter

Seventeen parameters in all, every one described in `C:\Repos\reports\plecta_app\parameters.md`.
These decide the result:

| knob | default | what it does |
|---|---|---|
| **Filament radius** | measured from the image | the FWHM across each filament, taken as the diameter; or half the annotated width; or one fixed radius. Sets the clearance `r_i + r_j`, the grazing test and the tube size, never the evidence |
| **Over/under solver** | hybrid | `hybrid` is what PLECTA ships and re-orders a whole component; `exact` reverses only relations on a real contradiction cycle, keeps more evidence and builds a deeper stack |
| **Height model** | flat | one height per filament; **Let filaments bend** solves a height profile along each filament under a minimum bend radius `rho² d / 6` (**Stiffness rho** 8.09, **Height-chain spacing** 6 px). The order and every 2-D result are unchanged |
| **Clear grazing overlaps too** | off | off is PLECTA's constraint set, crossings only, and the gate reports what interpenetrates; on also clears pairs that overlap without crossing |
| **Stacking of undecided pairs** | compact | how abstained pairs are placed: `compact` shares levels where filaments do not overlap and keeps the thinner film; `id_based` is PLECTA's instance-id rule |
| **Abstention threshold** | 0.40 | how large the score must be, either sign, before a side is claimed |
| **Pixel size** / **Show lengths in** | from metadata or file name | display and export only; the geometry is solved in pixels |

The bending option is one reversible unit, merged as `a70d913`: its Python
blocks are fenced by `-- bending option --` comments, and
`git revert -m 1 a70d913` removes it.

## What you see

* **projection**: the image with instances and crossings (white decided, amber
  abstained, red ring flipped by the global order).
* **depth**: the film as swept tubes in WebGL. Left-drag orbits, middle-drag
  pans, right-drag dollies, the wheel zooms to the cursor, `1`/`3`/`7` snap to
  front, side and top, `5` toggles orthographic, `R` resets. Colour by stack
  level, K layer, height, instance or greyscale. Under the bending option each
  tube follows its profile.
* **re-rendered SEM**: the film observed the way the microscope saw the
  sample, with Pearson r, RMSE and MAE against the input. **tune to input**
  fits only the appearance model and keeps the untuned score beside the tuned
  one, since only the untuned score is an independent check.

Hovering reads a crossing while crossing markers are drawn and a whole filament
when they are not; a click pins it, `Esc` releases it, and a pick in one view
lights up in the other. The report gives two depth counts: `K`, the layers the
decided over/unders force, and `stack levels`, the depth the solved film has.
With no evidence K is 1 while the film is still several levels deep.

**Parameter sets** save the parameters and a copy of PLECTA's tuned grouping
YAML into `plecta_presets/` inside the dataset folder, never a path to the
data.

## Output

`Export` writes `*_depth.json` (instances, crossings with their scores, the
full report), `*_centerlines3d.csv` (one row per point; under the bending
option the per-point heights are in the JSON's `z_profile`, the CSV carries
each filament's mean), `*_tubes.ply` / `*_tubes.obj`, and `*_resem.png`.

## Reference run

`B58-B3-S2_100_Electron_TLD_Custom_1.66_um__manual`: 307 filaments, 414
crossings of which 307 decided and 107 abstained, 1.08 nm/px. Measured
2026-09-24 on this machine:

| setting | K | stack levels | film | interpenetrating |
|---|---|---|---|---|
| defaults | 6 | 7 | 123.5 px, 133.5 nm | 189 |
| grazing overlaps cleared | 6 | 10 | 161.6 px, 174.6 nm | 0 |
| bending | 6 | 5 by height, 7 by order | 73.4 px, 79.4 nm | 356 |
| exact solver | 14 | 15 | 224.6 px, 242.7 nm | 137 |

A default run takes about 1.6 s, half of it measuring the width.
`tests/test_pipeline.py::TestReferenceNumbers` pins the annotated-width run
with grazing overlaps cleared (10 levels, 142.8 px) and skips where the data is
absent; set `PLECTA_APP_SCENE` to point it elsewhere.

## Documents

The documents are local, in `C:\Repos\reports`: `plecta\method.html` and
`plecta_app\guide.html` (what is computed, with figures), `plecta\bending.html`
(the bending option), `plecta_app\architecture.html` (how the code is laid
out), `plecta_app\verification.md` (what was measured) and
`plecta_app\parameters.md`, which `plecta_app\tools\generate_parameter_reference.py`
writes from the code and `tests/test_reference.py` checks is current.

## Layout

```text
run.py              entry point; finds an interpreter that works
plecta_app/
  depth.py          adapter over PLECTA, and where PLECTA is found
  scene.py          every input format, and what it decided
  centerlines.py    thinning, longest path and width, for raster inputs
  units.py          pixel size: where it is read from, how lengths are shown
  pipeline.py       the cached stages and the result document
  settings.py       every parameter; the UI is generated from it
  reference.py      what every reported number means
  render_sem.py     the forward model: reconstruction to SEM-like image
  tubes.py          the CSV and JSON writers (PLY and OBJ are PLECTA's)
  presets.py        named parameter sets, saved inside the dataset folder
  grouping_tune.py  PLECTA's grouping tuner as a background job
  server.py         loopback HTTP API, native file dialogs, static hosting
web/                vanilla ES modules, no build step
tests/              unittest suite, incl. the PLECTA interface contract
```
