# Ringdown modal parameter identification

A mechanical resonator was released from an initial deflection eight times, under eight different
mounting conditions. After each release a displacement sensor recorded the free decay ("ringdown")
of a single dominant mode.

## Inputs

- `/root/data/index.csv` lists the records with the columns `sample_id`, `file` (the record's CSV
  file name inside `/root/data/`), `fs_hz` (sampling rate in Hz), `n_samples`, `quantity` and `unit`.
- `/root/data/<sample_id>.csv` holds one record with the columns `t_s` (time in seconds, starting
  at 0) and `x_um` (displacement in micrometres).

Each record contains the decaying oscillation of one viscously damped mode plus a constant sensor
offset, a slow linear drift and white measurement noise. Damping ranges from very light (quality
factor in the hundreds) to heavy (damping ratio above 0.2).

## Task

For every record, identify the modal parameters of the single-degree-of-freedom oscillator
`x'' + 2*zeta*w0*x' + w0^2*x = 0`:

- `f0_hz`: the undamped natural frequency `f0 = w0 / (2*pi)`, in Hz. This is not the damped
  oscillation frequency `fd = f0*sqrt(1 - zeta^2)`.
- `zeta`: the damping ratio (dimensionless).

## Output

Write `/root/results/modal_parameters.csv`, a UTF-8 CSV file with the header
`sample_id,parameter,value` and exactly two rows per record: one with `parameter` equal to
`f0_hz` and one with `parameter` equal to `zeta`. `sample_id` must match `index.csv`, and every
`value` must be a finite decimal number. Column names are matched case-insensitively and extra
columns are ignored. Do not report other samples or parameters, and do not repeat a
(`sample_id`, `parameter`) pair.

Your values are compared with the true modal parameters of every record: `f0_hz` by relative error,
and `zeta` by relative error with a small absolute floor for lightly damped modes. The file must
satisfy the format above to be assessed at all.
