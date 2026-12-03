# Reference method

Fit the full free-decay model to every record by nonlinear least squares:
`x(t) = A*exp(-s*t)*cos(wd*t + phi) + c0 + c1*t`, then report `f0 = sqrt(wd^2 + s^2) / (2*pi)` and
`zeta = s / sqrt(wd^2 + s^2)`.

1. Initial damped frequency: peak of a zero-padded, Hann-windowed FFT of the linearly detrended
   record, refined by parabolic interpolation.
2. Initial decay rate: log-linear fit of the Hilbert envelope (central 90% of the record, where the
   envelope exceeds 20% of its maximum).
3. Refine `(s, wd)` on a small grid by variable projection: for fixed `(s, wd)` the amplitude, phase,
   offset and drift enter linearly and are solved by linear least squares.
4. Polish all six parameters with Levenberg-Marquardt (`scipy.optimize.least_squares`).

Offset and drift are estimated jointly with the mode, so they cannot bias the decay rate, and the
natural frequency is recovered from the damped frequency and the decay rate.

`solve.py` implements this method.
