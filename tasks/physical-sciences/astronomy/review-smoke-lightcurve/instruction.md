# 双台站变星测光的日混叠消解

根据随题提供的合成观测 data/lightcurve.csv，联合两台站的观测恢复主周期，并估计相对零点。time_day 单位为日，mag 为视星等，err_mag 为一次测量的标准误差。两个站的零点独立，光变相位与周期共享。候选周期范围为 0.5 至 8 天。提交 result.json，包含 period_day、offset_B_minus_A_mag 两个数值。用 diagnostics.md 解释如何区分主周期、倍频和日混叠峰。

两台站的 time_day 共用同一时间原点；相对零点取 B 站截距减 A 站截距，单位为星等。
