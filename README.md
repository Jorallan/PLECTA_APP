# PLECTA App

Local-first, geometry-only depth reconstruction for filament images. Give it
2-D instance centrelines (and, ideally, the grayscale they were annotated on)
and it decides which filament is on top at every projected crossing, imposes
one globally consistent vertical order, infers the minimum number of layers,
and places each instance at a metric height so that nothing interpenetrates.
Then it shows you the film and exports it.

It runs PLECTA's depth stage (`plecta/depth.py` in
[PLECTA](https://github.com/Jorallan/PLECTA)) — occlusion-continuity evidence
scored as a signed, noise-normalised margin with abstention, minimum-weight
feedback arc set, minimal-K layering, compact-stack metric z. Point the app at
a checkout with `PLECTA_SOURCE`, or install PLECTA into the same environment.

Each crossing reports a signed evidence score `s`; `sign(s)` says which
filament is on top, `|s|` is the confidence the ordering is weighted by, and
`|s| < 0.40` abstains. The `p` in the export is an uncalibrated monotone
relabelling of `s`, kept for schema compatibility — do not read it as a
probability.

**It is not a DEM generator.** No bending stiffness, no bead chains, no
contact mechanics, no filament migration. It reconstructs depth from an
image; it does not simulate how a film came to be arranged that way.

## Run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

.\.venv\Scripts\python.exe run.py                                # http://127.0.0.1:8770
.\.venv\Scripts\python.exe run.py --scene "C:\path\to\scene"     # headless report
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .      # 112 tests, ~5 s
```

`Start PLECTA App.bat` finds a Python and starts the same thing. If the one it
finds lacks numpy/scipy/Pillow — or has a broken LAPACK, which a conda base can
— `run.py` looks for an interpreter that works and relaunches itself there,
saying which one it picked. `.venv/` in this folder is checked first.

## Input

Point the **Instances** field at any of these (`File…` / `Folder…` open a native
Windows dialog):

| input | what happens |
|---|---|
| `*_centerlines.json` | annotated polylines and widths, used as they are |
| multilabel `.npz` | one page per instance, each thinned to a centreline |
| label image (integer TIFF/PNG) | one page per label value |
| multi-page TIFF | one page per frame |
| binary mask | grouped into instances by **PLECTA**, then thinned |
| a folder | searched for one of the above |

The registered grayscale is found beside the input, or set explicitly in
**Grayscale image** when a mask and its SEM live apart. One whose size does not
match the instances is refused rather than sampled at the wrong place. Without
one the geometry still solves, every crossing abstains, and the report says so.

Binary-mask grouping is PLECTA's own code, unmodified, from an install or a
checkout. Set `PLECTA_SOURCE`, or clone PLECTA beside this repository — the app
looks for a sibling `stubmatch/`, `PLECTA/` or `plecta/` folder. It needs
`networkx` and `scikit-image` (both in `requirements.txt`); every other input
format works without them.

## Parameters

Full reference — every parameter, every number in the report, and the constants
that are deliberately not parameters with the reason why:

```powershell
python docs/generate_parameter_reference.py    # writes docs/PARAMETERS.md
```

`docs/` is gitignored, so both the generator and what it writes stay local;
the tests that compare code against code still run everywhere, and the one
that checks the document is fresh skips where `docs/` was never checked out.

Ten, all independent, plus the three paths above:

| | |
|---|---|
| **Filament radius** | the FWHM measured off the image (the default, and taken as the diameter), half the annotated width, or one fixed radius |
| **Radius (px)** | the fixed value, and the fallback for any instance with no width |
| **Crossing merge distance** | intersection hits closer than this are one crossing |
| **Image evidence** | decide over/under from occlusion, or abstain everywhere |
| **Abstention threshold** | how strong the evidence margin has to be before a side is claimed |
| **Extra contact gap** | added to `r_i + r_j`; 0 means touching |
| **Stacking of undecided pairs** | `compact` colours the overlap graph so non-overlapping filaments share levels; `id_based` is PLECTA's instance-id order. Decided over/unders are obeyed either way |
| **Clear grazing overlaps** | off = PLECTA's constraint set (crossings only), and the gate reports the interpenetration that leaves; on = grazing pairs cleared too |
| **Pixel size** | 0 keeps everything in pixels; auto-detected from image metadata, or guessed from the file name |
| **Show lengths in** | pixels, nanometres or micrometres — display and export only |

Nothing derived is exposed: the evidence core is a flat 7.5 px with the window
at `max(22, 3·core)` and no radius entering the evidence path at all, the
single channel's weight is fixed by measurement rather than preference, and the
layer count is inferred, so there is no budget to set and no infeasible budget
to set it to. Which scoring rule ran is likewise not a preference — it is a
reproduction switch, and reproducing a stored record takes four fields set
together, so it lives in PLECTA rather than here.

## Parameter sets

Tuning costs minutes, so its result is saved rather than left to be remembered.
An accepted tune writes a **named parameter set** into the folder it was tuned
on, under `plecta_presets/` — beside the images, not in an application folder
the next machine will not have — and the **Parameter sets** panel lists every
set it finds in the loaded scene's folder and its parent, newest first. `Load`
applies it; `Look in…` adds another folder to the search; `Save set` snapshots
whatever is on screen now, tuned or not.

A set holds the app's parameters *and* a copy of PLECTA's tuned grouping YAML,
so moving the folder moves everything the set needs. Two things it deliberately
does not do: it never stores a path to your images — loading somebody else's set
must not be able to swap the data under the reconstruction — and if its copy of
the YAML has since been deleted, it still loads the parameters and says what is
gone rather than failing. Folders tuned before any of this existed are not a
dead end: a loose `plecta_tuned*.yaml` is listed too, as a configuration with no
parameters attached.

## Views

Three panes, toggled in the bar above them. All of it is display-only and never
touches the reconstruction.

* **projection** — the image with the instances and their crossings on top
  (white = decided, amber = abstained, red ring = flipped by the global order).
  Each layer — image, instances, crossings, grazing pairs — toggles on its own.
* **depth** — the solved film as swept tubes. Navigation follows Dragonfly /
  Avizo: left-drag orbits, middle-drag pans, right-drag dollies, the wheel zooms
  toward the cursor, double-click recentres, `1`/`3`/`7` snap to front/side/top,
  `5` toggles orthographic, `R` resets. Motion is damped, and the view re-fits
  on a pane resize until you take the camera. Colour by stack level, K layer,
  height, instance, or **greyscale** — a lit material with a specular sheen and
  a height cue, so a filament buried under others sits in shadow. The level and
  height ramps rise in brightness the whole way up, so "higher is brighter"
  holds whether or not the reader separates the hues.
* **re-rendered SEM** — the reconstruction observed the way the microscope
  observed the sample, for side-by-side comparison with the input. Pan and zoom
  are linked to the projection pane, and Pearson r / RMSE / MAE against the
  input are reported under it. **tune to input** fits the appearance model
  (defocus, depth fade, detector bias, yield exponent, background, focal plane)
  to the real micrograph; it never touches the reconstruction, and both the
  untuned and tuned scores stay on screen because only the untuned one is an
  independent check.

## Hovering

What the pointer picks follows what is drawn, and the bar above the projection
says which of the two is live. Picking something invisible would be a trap, and
picking both at once an ambiguity.

* **crossings** on — hovering reads crossings. The two rods of the one under
  the pointer are drawn in the two colours their numbers are printed in, so
  *rod 100 is on top of rod 150* is read off the picture rather than counted
  out.
* **crossings** and **grazing** off, **instances** on — hovering reads whole
  filaments. One lights up and the rest step back, and the panel reports its
  skeleton length, end-to-end distance and tortuosity, its measured width beside
  the radius the run actually used, its height, its stack level and its K layer,
  and how many crossings it is on top of, under, or undecided at.

Both work in the depth view as well as the projection — in 3-D the filament
nearest the camera wins, which is the one you can see — and a pick in either
view lights up in the other. Clicking pins, clicking again or `Esc` releases.

The **levels** bar highlights or isolates a range of stack levels in both views
at once.

Two depth counts are reported because they answer different questions.
`K decided` is PLECTA's layer count from evidence-decided relations only;
`stack levels` is the depth the solved film actually has. Strip the grayscale
off the reference scene and all 414 crossings abstain, so K falls to 1 — while
the same geometry still solves to 5 levels and 85.9 px, because two rods that
overlap in projection must clear each other whether or not the image could say
which was on top. **K = 1 means the evidence forces one layer, never that the
film is flat.** How deep the stack comes out is then set by `Stacking of
undecided pairs`, which places exactly the pairs K ignores: on that same
grayscale-free scene, 5 levels under `compact` against 20 under `id_based`
(measured 2026-08-24, grazing cleared).

## The control panel

Every section folds away from its heading — by click or by Enter, and the state
persists. Parameter help appears on hover or focus rather than taking up
permanent room, the two optional Scene paths sit behind **2 optional** so the
common case is what you see first, and **Reconstruct** stays pinned at the top
with a progress bar under it while the server is working. Tick **auto** beside
it to re-run when a control settles — sliders re-run on release, not while
dragging.

## Output

The `Export` panel writes any of:

* `*_depth.json` — instances, crossings with their evidence score, the
  probability relabelling of it and their abstentions, and the full solver
  report (including which scoring rule and threshold produced it)
* `*_centerlines3d.csv` — one row per centreline point with its solved z
* `*_tubes.ply` / `*_tubes.obj` — swept circular tubes, one object per instance
* `*_resem.png` — the re-rendered SEM image

## Layout

```text
run.py                  entry point; finds an interpreter that works
plecta_app/
  depth.py              adapter over PLECTA's physics, and where PLECTA is found
  scene.py              every input format, and what it decided
  centerlines.py        thinning, longest path and width, for raster inputs
  units.py              pixel size: where it is read from, how lengths are shown
  pipeline.py           the six cached stages, and the result document
  settings.py           every parameter, in one place; generates the UI
  reference.py          what every reported number means; feeds the generator
  render_sem.py         the forward model: reconstruction -> SEM-like image
  tubes.py              the CSV and JSON writers (PLY and OBJ are PLECTA's)
  presets.py            named parameter sets, saved inside the dataset folder
  grouping_tune.py      PLECTA's grouping tuner, as a polled background job
  server.py             loopback HTTP API, native file dialogs, static hosting
web/                    vanilla ES modules, no build step, no framework
  core.js               the page, the state, the API
  app.js                scene -> run -> report -> export, and all the wiring
  controls.js           the parameter panel, generated from the catalog
  views.js              the three panes and the shared pan/zoom
  view2d.js             projection: canvas 2-D
  view3d.js             depth: WebGL2 tubes
  inspector.js          what the pointer picks, and the panel explaining it
  presets.js            the parameter-set panel
  grouping.js           the grouping-tune panel
  palette.js            one colour vocabulary for both views
  units.js              how a pixel length is written down
tests/                  unittest suite, incl. the PLECTA interface contract
```

## Reference numbers

`B58-B3-S2_100_Electron_TLD_Custom_1.66_um__manual` (307 instances, 28 842
centreline points, 1536×1024):

Measured 2026-08-23 and re-checked 2026-08-27, with `Clear grazing overlaps
too` **on** and `Stacking of undecided pairs` = `compact` (the default), under
PLECTA's shipped `noise_floored` evidence rule at `abstain_score = 0.40`. Every
count is unchanged; the timings are this machine's:

```
414 crossings, 307 decided, 107 abstained, 57 flipped, 5 raw cycles
88 components (87 solved exactly), 445 grazing overlaps cleared
K = 6 layers, 10 stack levels, film thickness 142.8 px, 0 interpenetrating
0.54 s total (0.02 s on a re-run with a changed threshold — the image is
not re-measured, only the decision is re-made)
```

At the **defaults** — grazing overlaps left free, which is PLECTA's own
constraint set — the same scene gives 7 stack levels, 112.2 px and 165
interpenetrating pairs, which the gate reports rather than repairs.

`tests/test_pipeline.py::TestReferenceNumbers` pins the cleared-grazing row, and
its docstring records what moved and why.
