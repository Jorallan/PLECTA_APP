# PLECTA App

Local-first, geometry-only depth reconstruction for filament images. Give it
2-D instance centrelines (and, ideally, the grayscale they were annotated on)
and it decides which filament is on top at every projected crossing, imposes
one globally consistent vertical order, infers the minimum number of layers,
and places each instance at a metric height so that nothing interpenetrates.
Then it shows you the film and exports it.

It runs PLECTA's depth stage (`plecta/depth.py` in
[PLECTA](https://github.com/Jorallan/PLECTA)) — occlusion-continuity
evidence, calibrated probabilities with abstention, minimum-weight feedback
arc set, minimal-K layering, compact-stack metric z. Point the app at a
checkout with `PLECTA_SOURCE`, or install PLECTA into the same environment.

**It is not a DEM generator.** No bending stiffness, no bead chains, no
contact mechanics, no filament migration. It reconstructs depth from an
image; it does not simulate how a film came to be arranged that way.

## Run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

.\.venv\Scripts\python.exe run.py                                # http://127.0.0.1:8770
.\.venv\Scripts\python.exe run.py --scene "C:\path\to\scene"     # headless report
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .      # 63 tests, ~2 s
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
looks for a sibling `stubmatch/` or `PLECTA/` folder. It needs `networkx` and
`scikit-image` (both in `requirements.txt`); every other input format works
without them.

## Parameters

Full reference — every parameter, every number in the report, and the constants
that are deliberately not parameters with the reason why:

```powershell
python docs/generate_parameter_reference.py    # writes docs/PARAMETERS.md
```

`docs/` is gitignored, so both the generator and what it writes stay local;
the tests that compare code against code still run everywhere, and the one
that checks the document is fresh skips where `docs/` was never checked out.

Ten, all independent, plus the two paths above:

| | |
|---|---|
| **Filament radius** | half the annotated width, or one fixed radius |
| **Crossing merge distance** | intersection hits closer than this are one crossing |
| **Image evidence** | decide over/under from occlusion, or abstain everywhere |
| **Abstention band** | how unsure is too unsure to call |
| **Extra contact gap** | added to `r_i + r_j`; 0 means touching |
| **Stacking of undecided pairs** | `compact` colours the overlap graph so non-overlapping filaments share levels; `id_based` is PLECTA's instance-id order. Decided over/unders are obeyed either way |
| **Clear grazing overlaps** | off = PLECTA's constraint set (crossings only), and the gate reports the interpenetration that leaves; on = grazing pairs cleared too |
| **Pixel size** | 0 keeps everything in pixels; auto-detected from image metadata, or guessed from the file name |
| **Show lengths in** | pixels, nanometres or micrometres — display and export only |

Nothing derived is exposed: the evidence window follows the radii, the
calibrated logistic weights are a calibration rather than a preference, and the
layer count is inferred, so there is no budget to set and no infeasible budget
to set it to.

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
  a height cue, so a filament buried under others sits in shadow.
* **re-rendered SEM** — the reconstruction observed the way the microscope
  observed the sample, for side-by-side comparison with the input. Pan and zoom
  are linked to the projection pane, and Pearson r / RMSE / MAE against the
  input are reported under it. **tune to input** fits the appearance model
  (defocus, depth fade, detector bias, yield exponent, background, focal plane)
  to the real micrograph; it never touches the reconstruction, and both the
  untuned and tuned scores stay on screen because only the untuned one is an
  independent check.

The **levels** bar highlights or isolates a range of stack levels in both 2-D
and 3-D at once. Two depth counts are reported: `K decided` is PLECTA's layer
count from evidence-decided relations only, and `stack levels` is the depth the
solved film actually has (they differ whenever crossings abstain — with no
grayscale, K is 1 and the stack is still 20 deep).

## The control panel

Every section folds away from its heading (the state persists), parameter help
appears on hover rather than taking up permanent room, and **Reconstruct** stays
pinned at the top. Tick **auto** beside it to re-run when a control settles —
sliders re-run on release, not while dragging.

## Output

The `Export` panel writes any of:

* `*_depth.json` — instances, crossings with their probabilities and
  abstentions, and the full solver report
* `*_centerlines3d.csv` — one row per centreline point with its solved z
* `*_tubes.ply` / `*_tubes.obj` — swept circular tubes, one object per instance
* `*_resem.png` — the re-rendered SEM image

## Layout

```text
run.py                  entry point
plecta_app/
  depth.py              the physics: crossings, evidence, order, layers, z
  scene.py              every input format, and what it decided
  centerlines.py        thinning, longest path and width, for raster inputs
  render_sem.py         the forward model: reconstruction -> SEM-like image
  pipeline.py           staged, cached engine
  settings.py           every parameter, in one place; generates the UI
  tubes.py              swept tubes, PLY / OBJ / CSV / JSON writers
  server.py             loopback HTTP API, native file dialogs, static hosting
web/                    vanilla ES modules, no build step
tests/                  unittest suite, incl. parity against real PLECTA
```

## Reference numbers

`B58-B3-S2_100_Electron_TLD_Custom_1.66_um__manual` (307 instances, 28 842
centreline points, 1536×1024):

```
414 crossings, 381 decided, 33 abstained, 75 flipped, 7 raw cycles
445 grazing overlaps cleared
K = 8 layers, film thickness 258 px, 0 interpenetrating pairs
0.61 s total (0.04 s on a re-run with a changed threshold)
```
