# Terminal-Bench-Science checks

The three shell scripts in `ci_checks/` are unmodified copies from
[Terminal-Bench-Science at 3a89611](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c/ci_checks).
The upstream Apache-2.0 license accompanies these files in `LICENSE`.

Sci2Env passes explicit task directories to each script. Proposal-only PRs do not run Harbor package checks. The scripts check a separate verifier image, explicit CPU architecture pins, and unconstrained use of nproc. They do not build images or execute tasks.
