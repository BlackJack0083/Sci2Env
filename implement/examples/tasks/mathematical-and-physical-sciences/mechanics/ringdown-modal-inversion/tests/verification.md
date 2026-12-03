# Verification

The deliverable `/root/results/modal_parameters.csv` is first checked against the output format in
the instruction (parsable UTF-8 CSV, required columns, finite numeric values, no duplicates). A file
that fails the format check scores zero. The reported (`sample_id`, `parameter`) pairs must then
match the reference set exactly: missing and extra entries both fail.

Each value is then compared with the true modal parameter of its record. The records are
synthetic, so the truth is exact: it is the parameter the seeded generator used, not the output of
any fitting method. Every record is scored, so a method that only handles light damping fails.

## 验收指标

| id | select | tolerance | rationale |
|---|---|---|---|
| f0_accuracy | parameter=f0_hz | rel 0.006 | Reference fit and matrix-pencil route stay below 0.63x over a 40-seed audit; reporting the damped frequency as f0 breaches it on the three heavily damped records (>=3.3x). |
| zeta_accuracy | parameter=zeta | rel 0.05 or abs 0.0003 | Both defensible routes stay below 0.37x over 40 seeds; peak log-decrement without offset removal and FFT half-power bandwidth breach it by >=18x. The absolute floor covers the lightest modes (zeta ~ 0.003). |

## 正反例

| file | expect | caught_by | note |
|---|---|---|---|
| examples/positive/alt_pencil.csv | pass | | Independent route: matrix-pencil pole estimation (no iterative fit). |
| examples/negative/fd_as_f0.csv | fail | f0_accuracy | Reports the damped frequency fd as the natural frequency f0. |
| examples/negative/omega_as_hz.csv | fail | f0_accuracy | Reports w0 in rad/s in the Hz column. |
| examples/negative/logdec_raw.csv | fail | f0_accuracy, zeta_accuracy | Log-decrement on raw peaks without removing offset and drift. |
| examples/negative/fft_halfpower.csv | fail | f0_accuracy, zeta_accuracy | Half-power bandwidth of an unwindowed FFT (resolution-limited). |
