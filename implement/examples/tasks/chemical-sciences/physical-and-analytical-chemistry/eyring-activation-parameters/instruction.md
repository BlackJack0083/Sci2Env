# 由变温速率常数求活化焓与活化熵

六个一级反应各在若干温度下测得了速率常数。请按过渡态理论确定每个反应的活化焓与活化熵。

## 输入

- `/root/data/index.csv` 列出全部反应，列为 `reaction_id`、`file`（该反应在 `/root/data/` 中的 CSV 文件名）、`n_points`（温度点数）、`temperature_unit` 和 `rate_unit`。
- `/root/data/<reaction_id>.csv` 是一个反应的数据，列为 `temp_c`（温度，摄氏度）和 `k_s`（一级速率常数，单位 s⁻¹）。

每个速率常数带有独立的乘性测量误差，相对标准差约 0.7%。

## 任务

按 Eyring 方程（透射系数取 1），并假设在测量温度范围内活化焓与活化熵不随温度变化：

`k = (kB*T/h) * exp(dS/R) * exp(-dH/(R*T))`

其中 `T` 为热力学温度（K），`kB = 1.380649e-23 J/K`，`h = 6.62607015e-34 J*s`，`R = 8.314462618 J/(mol*K)`。对每个反应求：

- `dH_kJ_per_mol`：活化焓 ΔH‡，单位 kJ/mol；
- `dS_J_per_mol_K`：活化熵 ΔS‡，单位 J/(mol·K)。

## 输出

写出 `/root/results/activation_parameters.csv`：UTF-8 编码的 CSV 文件，表头为 `reaction_id,quantity,value`，每个反应恰好两行，`quantity` 分别为 `dH_kJ_per_mol` 和 `dS_J_per_mol_K`。`reaction_id` 必须与 `index.csv` 一致，每个 `value` 必须是有限的十进制数。列名不区分大小写，多余的列会被忽略。不要报告其他反应或量，也不要重复同一个（`reaction_id`, `quantity`）组合。

你给出的数值会与每个反应的真实活化参数按绝对误差比较。文件必须先满足上述格式，才会进入数值比较。
