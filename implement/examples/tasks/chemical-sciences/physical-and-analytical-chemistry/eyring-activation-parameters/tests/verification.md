# 验证方式

交付物 `/root/results/activation_parameters.csv` 先按题面规定的输出格式检查（可解析的 UTF-8 CSV、必需的列、有限数值、无重复）。格式不合格记 0 分。随后要求报告的（`reaction_id`, `quantity`）组合与参考集合完全一致，缺项与多项都不通过。

每个数值再与该反应的真实活化参数按绝对误差比较。数据是合成的，真值就是带固定种子的生成器所用的参数，不依赖任何拟合方法。六个反应全部计分，温度点少、跨度窄的反应也必须达标。

## 验收指标

| id | select | tolerance | rationale |
|---|---|---|---|
| dh_accuracy | quantity=dH_kJ_per_mol | abs 1.0 | 参考解（Eyring 线性化最小二乘）与独立路线（对 k 的非线性最小二乘）在 40 个种子上最差为 0.46×；把 Arrhenius 活化能当作 ΔH‡ 在每个种子上都至少达到 2.6×。 |
| ds_accuracy | quantity=dS_J_per_mol_K | abs 3.5 | 两条正确路线在 40 个种子上最差为 0.43×；由指前因子换算 ΔS‡ 时漏掉因子 e（偏差恒为 R）在每个种子上都至少达到 2.3×。 |

## 正反例

| file | expect | caught_by | note |
|---|---|---|---|
| examples/positive/nls_direct.csv | pass | | 独立路线：直接对 k 做相对残差的非线性最小二乘，不做线性化。 |
| examples/negative/arrhenius_ea.csv | fail | dh_accuracy, ds_accuracy | 把 Arrhenius 活化能 Ea 当作 ΔH‡（相差 RT），并由 ln A 直接换算 ΔS‡。 |
| examples/negative/celsius.csv | fail | dh_accuracy, ds_accuracy | 把摄氏温度当作开尔文代入。 |
| examples/negative/log10_slope.csv | fail | dh_accuracy, ds_accuracy | 用 log10 线性化，却仍用 R 换算斜率（漏掉 ln 10）。 |
| examples/negative/missing_e.csv | fail | ds_accuracy | ΔH‡ 换算正确，但由指前因子换算 ΔS‡ 时漏掉因子 e。 |
