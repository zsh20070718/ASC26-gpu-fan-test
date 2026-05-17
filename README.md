# GPU Fan Sweep

本目录用于测试 GPU 满载时，BMC 风扇转速对 GPU 温度、功耗、频率和 FLOPS 的影响。

完整脚本是 `fan_gpu_sweep.py`，已经是独立可执行脚本。它会通过浪潮 BMC API 调风扇，通过 `gpu_stress` 或 `gpu_burn` 给 GPU 上负载，并把 GPU/CPU/fan 的温度、功耗、频率、FLOPS 汇总到 CSV。

新开的 agent 先读 `AGENT_RUNBOOK.md`。它是面向 101/102/103 多机操作的最短手册，包含 preview、dry-run、正式运行、输出检查和故障恢复命令。

## Entry Points

| 场景 | 入口 | 说明 |
| --- | --- | --- |
| 单机风扇/烤机实验 | `./fan_gpu_sweep.py` | 在当前机器上设置本机 BMC 风扇并压测本机 GPU |
| 多机并发实验 | `./run_multi_host_sweep.py` | 在 101 上发起，通过 SSH 并发运行 101/102/103 |
| 新 agent 操作手册 | `AGENT_RUNBOOK.md` | 新开 agent 优先读这个文件 |

## Scope

- 目标机器：单机脚本可跑当前机器；多机 wrapper 已按 101/102/103 共享盘场景整理。
- 共享路径：`/mnt/beegfs/personal/fdusc/gpu-fan-test`，101/102/103 上路径一致。
- 风扇控制：浪潮 BMC Web API；`ipmitool` 只用于自动发现 BMC 地址，不用于调风扇。
- 默认压测：`/home/fdusc/gpu-test/gpu_stress`。
- 多机推荐压测：`/mnt/beegfs/personal/fdusc/gpu-fan-test/bin/gpu_stress`，避免 102/103 缺本地 `gpu_stress`。
- 备用压测：`/home/fdusc/gpu-burn/gpu_burn`。
- 默认风扇扫描：`100,90,80,70,60,50,40,30,20,10`。
- 默认安全线：任意 GPU 达到 `80C` 立即停压测、风扇拉到 `100%`、退出非零。

## Script

脚本入口：

```bash
./fan_gpu_sweep.py --help
```

多机并发入口：

```bash
./run_multi_host_sweep.py --help
```

多机实际操作优先按 `AGENT_RUNBOOK.md` 走。下面只保留核心规则和示例。

`run_multi_host_sweep.py` 只负责从当前共享目录并发 SSH 到多台机器运行 `fan_gpu_sweep.py`。烤机参数不写死，全部放在 `--` 后面原样传给 `fan_gpu_sweep.py`。每台机器会写入独立目录 `<out-root>/<host>/`，最后额外生成 `multi_host_summary.csv`。

示例：在 101 上同时跑 101/102/103，风扇 60%，测量 5 分钟：

```bash
export S_TUI_BMC_USERNAME=admin
export S_TUI_BMC_PASSWORD=admin

./run_multi_host_sweep.py \
  --hosts 10.16.180.101,10.16.180.102,10.16.180.103 \
  --out-root results/triple_60pct_5min_$(date +%Y%m%d_%H%M%S) \
  --ssh-option=-oBatchMode=yes \
  --ssh-option=-oConnectTimeout=10 \
  -- \
  --fan-duties 60 \
  --load-mode continuous \
  --stress-kind gpu_stress \
  --stress-binary /mnt/beegfs/personal/fdusc/gpu-fan-test/bin/gpu_stress \
  --stress-seconds 305 \
  --point-seconds 300 \
  --settle-seconds 0 \
  --precision tf32 \
  --n 32768 \
  --batch 16 \
  --report-interval 10 \
  --sample-interval 1 \
  --max-gpu-temp 80 \
  --max-gpu-mem-temp 90 \
  --final-fan auto \
  --overtemp-final-fan full
```

说明：

- `S_TUI_BMC_USERNAME`、`S_TUI_BMC_PASSWORD`、`S_TUI_BMC_VERIFY_TLS` 会通过 SSH stdin 转发到远端，不要求远端 shell 预先 export。
- `S_TUI_BMC_URL` 默认不会转发，避免三台机器误用同一个 BMC；让 `fan_gpu_sweep.py` 在每台机器上自动发现本机 BMC。
- 如果确实要显式传远端环境变量，可以用 `--env NAME=VALUE` 或 `--forward-env NAME`。
- 如果只想看远端会执行什么，不实际 SSH 烤机，加 `--preview`。

如果可执行权限丢了：

```bash
chmod +x fan_gpu_sweep.py
chmod +x run_multi_host_sweep.py
```

必要环境变量：

```bash
export S_TUI_BMC_USERNAME=admin
export S_TUI_BMC_PASSWORD=admin
```

也可以不用 `export`，直接写在命令前面。

`S_TUI_BMC_URL` 不再是必需项，行为和新版 `s-tui2` 一致：默认通过 `ipmitool lan print`、`sudo -n ipmitool lan print` 或 `sudo ipmitool lan print` 自动发现本机 BMC IP。只有自动发现失败，或需要固定某个 BMC 地址时，才需要显式设置：

```bash
export S_TUI_BMC_URL=https://<bmc-ip>
```

等价地，也可以在脚本参数里传 `--bmc-url https://<bmc-ip>`。

核心参数：

| 参数 | 作用 | 建议值 |
| --- | --- | --- |
| `--bmc-url` | 手动指定 BMC 地址；默认自动发现 | 只在自动发现失败时填写 |
| `--fan-duties` | 要测试的风扇占空比列表 | `100,90,80,70,60,50,40,30,20,10` |
| `--load-mode` | 压测模式 | `continuous` |
| `--stress-kind` | 压测程序类型 | `gpu_stress` |
| `--stress-binary` | 压测程序路径 | 单机可用 `/home/fdusc/gpu-test/gpu_stress`；多机建议 `/mnt/beegfs/personal/fdusc/gpu-fan-test/bin/gpu_stress` |
| `--stress-seconds` | 压测进程总时长 | 脚本会自动拉长到覆盖完整扫描 |
| `--point-seconds` | 每个风扇档位正式采样时长 | `60` 或更长 |
| `--settle-seconds` | 调风扇后等待稳定的时长 | 正式跑建议 `30` |
| `--sample-interval` | 采样间隔 | `1` |
| `--max-gpu-temp` | GPU 温度保护阈值 | `80` |
| `--max-gpu-mem-temp` | GPU 显存/HBM 温度保护阈值 | `90` |
| `--precision` | `gpu_stress` 计算精度 | `tf32` |
| `--n` | GEMM 矩阵大小 | `32768` |
| `--batch` | 每次同步前 GEMM 数量 | `8` 或 `16` |
| `--report-interval` | `gpu_stress` FLOPS 输出间隔 | `10` |
| `--final-fan` | 正常结束后的风扇模式 | `auto` |
| `--overtemp-final-fan` | 过温/中断后的风扇模式 | `full` |

## Guideline

正式实验按下面顺序做。

### 1. Precheck

确认 GPU 和压测程序可用：

```bash
nvidia-smi
/home/fdusc/gpu-test/gpu_stress --list
```

确认 BMC 账号可用。可以先用 `s-tui2` 的上个活验证：

```bash
cd ~/s-tui2
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
python -m s_tui.s_tui --enable-fan-control --fan-control-vendor inspur
```

回到本项目目录：

```bash
cd /mnt/beegfs/personal/fdusc/gpu-fan-test
```

先 dry-run 看命令计划，不会动风扇，也不会上负载：

```bash
./fan_gpu_sweep.py \
  --dry-run \
  --fan-duties 100,90 \
  --stress-seconds 60 \
  --point-seconds 10 \
  --settle-seconds 0
```

### 2. Smoke Test

先只跑 `100%` 风扇一档，确认脚本能采到温度、功耗、风扇 RPM 和 FLOPS。

```bash
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
./fan_gpu_sweep.py \
  --fan-duties 100 \
  --load-mode continuous \
  --stress-kind gpu_stress \
  --stress-binary /home/fdusc/gpu-test/gpu_stress \
  --stress-seconds 90 \
  --point-seconds 60 \
  --settle-seconds 0 \
  --precision tf32 \
  --n 32768 \
  --batch 16 \
  --report-interval 10 \
  --sample-interval 1 \
  --max-gpu-temp 80 \
  --max-gpu-mem-temp 90
```

Smoke test 通过标准：

- `summary.csv` 里 `overtemp` 是 `0`。
- `summary.csv` 里 `avg_gpu_util_pct` 接近 `100`。
- `summary.csv` 里 `avg_latest_tflops_sum` 有值。
- `summary.csv` 里 `avg_fan_rpm` 有值。
- `stress_continuous.log` 里能看到 `GPU X progress: ... window=... TFLOPS`。

101 上一次通过的短测结果大致是：

```text
fan_duty_pct=100
max_gpu_temp_c=59.000
avg_gpu_power_w_sum=596.022
avg_gpu_sm_clock_mhz=1129.800
avg_gpu_util_pct=100.000
avg_latest_tflops_sum=229.551
latest_tflops_sum_max=230.430
avg_fan_rpm=22495.473
```

### 3. Full Sweep

正式扫描建议从高风扇到低风扇，避免低风扇开局导致温度瞬间拉高。

```bash
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
./fan_gpu_sweep.py \
  --fan-duties 100,90,80,70,60,50,40,30,20,10 \
  --load-mode continuous \
  --stress-kind gpu_stress \
  --stress-binary /home/fdusc/gpu-test/gpu_stress \
  --stress-seconds 600 \
  --point-seconds 60 \
  --settle-seconds 30 \
  --precision tf32 \
  --n 32768 \
  --batch 8 \
  --report-interval 10 \
  --sample-interval 1 \
  --max-gpu-temp 80 \
  --max-gpu-mem-temp 90
```

说明：

- `continuous` 模式只启动一次压测，然后在负载不中断的情况下逐档改风扇。
- `--settle-seconds 30` 会在每次改风扇后继续带载等待 30 秒，等待风扇和 BMC 读数稳定。
- 如果 `--stress-seconds` 不够覆盖完整扫描，脚本会自动拉长。
- 每档正式统计只使用 `phase=measure` 的样本，不把 `phase=settle` 算进 `summary.csv`。

如果只想做快速全扫，可以把 `--settle-seconds 0`，但正式数据建议保留稳定时间。

学长要求“烤久一点/任务更重”时，建议每档正式采样 300 秒，并使用 `--batch 16`：

```bash
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
./fan_gpu_sweep.py \
  --fan-duties 100,90,80,70,60,50 \
  --load-mode continuous \
  --stress-kind gpu_stress \
  --stress-binary /home/fdusc/gpu-test/gpu_stress \
  --stress-seconds 2400 \
  --point-seconds 300 \
  --settle-seconds 30 \
  --precision tf32 \
  --n 32768 \
  --batch 16 \
  --report-interval 10 \
  --sample-interval 1 \
  --max-gpu-temp 80 \
  --max-gpu-mem-temp 90
```

上一次 60 秒全扫中 `40%` 已触发 `80C` 保护，所以 300 秒正式长测默认只扫到 `50%`。如果必须把 `40%` 作为边界点再测，把 `--fan-duties` 改为 `100,90,80,70,60,50,40`，但大概率会在 `40%` 提前停止。

### 4. Nsight Systems Profile

如果要按学长给的 `nsys profile` 路线跑，在上面的命令后面加：

```bash
--nsys-profile
```

完整单档 profile 示例：

```bash
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
./fan_gpu_sweep.py \
  --fan-duties 100 \
  --load-mode continuous \
  --stress-kind gpu_stress \
  --stress-binary /home/fdusc/gpu-test/gpu_stress \
  --stress-seconds 90 \
  --point-seconds 60 \
  --settle-seconds 0 \
  --precision tf32 \
  --n 32768 \
  --batch 16 \
  --report-interval 10 \
  --sample-interval 1 \
  --max-gpu-temp 80 \
  --max-gpu-mem-temp 90 \
  --nsys-profile
```

如果机器上必须用 `sudo nsys profile`，再加：

```bash
--nsys-sudo
```

脚本等价包出来的 profile 参数是：

```bash
nsys profile \
  -o <out_dir>/nsys_continuous \
  --force-overwrite=true \
  --trace=cuda,nvtx,osrt \
  --sample=cpu \
  --cuda-memory-usage=true \
  --gpu-metrics-devices=all \
  /home/fdusc/gpu-test/gpu_stress ...
```

### 5. gpu_burn Mode

如果要用 `gpu_burn 1800`：

```bash
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
./fan_gpu_sweep.py \
  --fan-duties 100,90,80,70,60,50,40,30,20,10 \
  --load-mode continuous \
  --stress-kind gpu_burn \
  --stress-binary /home/fdusc/gpu-burn/gpu_burn \
  --stress-seconds 1800 \
  --point-seconds 180 \
  --settle-seconds 30 \
  --sample-interval 1 \
  --max-gpu-temp 80 \
  --max-gpu-mem-temp 90
```

注意：

- `gpu_burn` 一般不会输出和 `gpu_stress` 相同格式的 TFLOPS。
- 用 `gpu_burn` 时，`avg_latest_tflops_sum` 通常为空。
- 要记录 FLOPS，优先用 `gpu_stress`。

## Outputs

输出目录默认是：

```text
results/fan_gpu_sweep_<timestamp>/
```

主要文件：

| 文件 | 内容 |
| --- | --- |
| `summary.csv` | 每个风扇档位一行的汇总结果 |
| `samples.csv` | 全部原始时序样本 |
| `gpu_info.csv` | GPU index、UUID、serial、型号、PCI bus、power limit |
| `stress_continuous.log` | continuous 模式下压测 stdout/stderr |
| `stress_fanXXX.log` | per-duty 模式下每档压测日志 |
| `run_meta.json` | 本次运行参数，BMC 密码已脱敏 |
| `nsys_continuous.nsys-rep` | 开启 `--nsys-profile` 后的 Nsight report |

## How To Read Summary

重点看 `summary.csv`：

| 字段 | 含义 |
| --- | --- |
| `fan_duty_pct` | 当前测试风扇占空比 |
| `overtemp` | 是否触发 GPU 过温保护，`1` 表示触发 |
| `max_gpu_temp_c` | 该档位测量期间 GPU 最高温 |
| `avg_gpu_temp_c` | 该档位测量期间 GPU 平均温 |
| `max_gpu_memory_temp_c` | nvidia-smi 可读时的 GPU 显存/HBM 最高温 |
| `avg_gpu_memory_temp_c_max` | nvidia-smi 可读时的 GPU 显存/HBM 最高温均值 |
| `avg_gpu_memory_used_mib_sum` | 所有 GPU 显存占用总和均值 |
| `avg_gpu_memory_util_pct` | GPU memory utilization 平均值 |
| `avg_gpu_power_w_sum` | 所有 GPU 平均总功耗 |
| `max_gpu_power_w_sum` | 所有 GPU 最大总功耗 |
| `avg_gpu_sm_clock_mhz` | GPU SM clock 平均值 |
| `avg_gpu_video_clock_mhz` | GPU video clock 平均值，驱动支持时有值 |
| `avg_gpu_util_pct` | GPU utilization 平均值 |
| `gpu_throttle_active_samples` | 有 GPU throttle reason active 的样本数 |
| `gpu_throttle_sw_power_cap_samples` | SW power cap throttle 样本数 |
| `gpu_throttle_hw_slowdown_samples` | HW slowdown 样本数 |
| `gpu_throttle_hw_thermal_slowdown_samples` | HW thermal slowdown 样本数 |
| `gpu_throttle_hw_power_brake_slowdown_samples` | HW power brake slowdown 样本数 |
| `avg_latest_tflops_sum` | continuous 模式下该档平均 GPU TFLOPS 合计 |
| `latest_tflops_sum_max` | continuous 模式下该档最大 GPU TFLOPS 合计 |
| `final_tflops_sum` | per-duty 模式下压测自然结束后的 TFLOPS 合计 |
| `avg_cpu_temp_c_max` | OS 侧 CPU 温度最大值的平均 |
| `avg_bmc_cpu_temp_c_max` | BMC 侧 CPU 温度最大值的平均 |
| `avg_bmc_cpu_power_w_sum` | BMC 侧 CPU 功耗 |
| `max_bmc_gpu_temp_c` | BMC 侧 GPU core 最高温 |
| `avg_bmc_gpu_temp_c_max` | BMC 侧 GPU core 最高温均值 |
| `max_bmc_gpu_mem_temp_c` | BMC 侧 GPU memory 最高温 |
| `avg_bmc_gpu_mem_temp_c_max` | BMC 侧 GPU memory 最高温均值 |
| `avg_bmc_inlet_temp_c` | BMC inlet 温度 |
| `avg_bmc_outlet_temp_c` | BMC outlet 温度 |
| `avg_bmc_pcie_temp_c_max` | BMC PCIe/HCA 温度 |
| `avg_bmc_memory_power_w_sum` | BMC memory power |
| `avg_bmc_psu_input_power_w_sum` | BMC PSU input/PIN 功耗 |
| `avg_bmc_psu_output_power_w_sum` | BMC PSU output/POUT 功耗 |
| `avg_fan_rpm` | 风扇 RPM 平均值 |
| `min_fan_rpm` | 风扇 RPM 最小值 |
| `max_fan_rpm` | 风扇 RPM 最大值 |
| `avg_fan_power_w_sum` | BMC 侧 fan power |
| `avg_bmc_total_power_w` | BMC 侧整机功耗 |
| `sample_count` | 参与 summary 的测量样本数 |

`continuous` 模式下，正式看 `avg_latest_tflops_sum` 和 `latest_tflops_sum_max`。`final_tflops_sum` 为空是正常的，因为脚本会在风扇扫描完成后主动停止压测，不等 `gpu_stress` 自然打印最终 summary。

`per-duty` 模式下，正式看 `final_tflops_sum`。该模式每个风扇档位会重启一次压测。

## Data Quality Checklist

正式结果需要满足：

- `overtemp=0`，否则该档位及之后低风扇数据不能直接用。
- `avg_gpu_util_pct` 接近 `100`，否则 GPU 没有满载。
- `avg_gpu_power_w_sum` 在预期范围内，例如两张 300W A800 应接近 `600W`。
- `avg_latest_tflops_sum` 有值，且 `stress_continuous.log` 里有 `window=... TFLOPS`。
- `max_bmc_gpu_mem_temp_c` 和 `max_gpu_memory_temp_c` 不应超过现场认可的显存/HBM 温度安全线。
- `gpu_throttle_hw_thermal_slowdown_samples` 如果非零，说明该档已经出现硬件热降频。
- `avg_fan_rpm` 随 `fan_duty_pct` 下降而下降，否则风扇控制可能没生效。
- `sample_count` 足够大，例如 `point-seconds=60` 且 `sample-interval=1` 时，应该有几十个样本。
- `bmc_samples_ok` 在 `samples.csv` 里应大多为 `1`，否则 BMC 采样不稳定。

## Safety

- 不要从低风扇档开始正式测试，先从 `100%` 开始。
- 不要把 `--max-gpu-temp` 提高到超过 `80`，除非现场明确允许。
- 不要把 `--max-gpu-mem-temp` 提高到超过 `90`，除非现场明确允许。
- 如果看到温度快速接近 `80C`，直接 `Ctrl-C`；脚本会按中断逻辑尝试把风扇拉到 `100%`。
- 过温或中断时默认 `--overtemp-final-fan full`，即保持风扇 `100%`。
- 正常结束时默认 `--final-fan auto`，即恢复 BMC 自动风扇策略。

手动拉满风扇可以跑：

```bash
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
./fan_gpu_sweep.py \
  --dry-run \
  --fan-duties 100
```

上面只是 dry-run，不会真的设置风扇。真正要手动拉满，跑一个很短的 100% 点并用 `--final-fan full`：

```bash
S_TUI_BMC_USERNAME=admin \
S_TUI_BMC_PASSWORD=admin \
./fan_gpu_sweep.py \
  --fan-duties 100 \
  --stress-seconds 5 \
  --point-seconds 1 \
  --settle-seconds 0 \
  --final-fan full \
  --max-gpu-temp 80 \
  --max-gpu-mem-temp 90
```

## Troubleshooting

`summary.csv` 里 `avg_latest_tflops_sum` 为空：

- 检查是不是用了 `gpu_burn`，它通常不输出 TFLOPS。
- 检查 `stress_continuous.log` 里有没有 `GPU X progress: ... window=... TFLOPS`。
- 检查 `--report-interval` 是否大于 `--point-seconds`。建议 `--report-interval 10`，`--point-seconds >= 60`。

`avg_cpu_power_w_sum` 为空：

- 这是正常情况，如果机器不是 Intel RAPL 或 RAPL 不可读。
- 101 上 CPU 温度来自 `k10temp`，CPU 功耗以 BMC 的 `avg_bmc_cpu_power_w_sum` 为准。

`bmc_total_power_w` 或 `fan_power_w_sum` 前几十秒爬升：

- 这是 BMC 传感器和风扇状态稳定过程。
- 正式实验建议设置 `--settle-seconds 30`。

脚本报 BMC 登录失败：

- 检查 `S_TUI_BMC_USERNAME`、`S_TUI_BMC_PASSWORD` 是否正确。
- 如果自动发现 BMC 失败，检查本机 `ipmitool lan print` 是否可用，或临时设置 `S_TUI_BMC_URL=https://<bmc-ip>` / `--bmc-url https://<bmc-ip>`。
- 当前脚本只支持 BMC plain API login；如果 BMC 要求加密登录，需要扩展登录逻辑。

脚本报 `nvidia-smi is not in PATH`：

- 先修 NVIDIA driver/userspace 工具链。
- 不建议在 `nvidia-smi` 不可用时盲跑正式测试。

脚本报 GPU OOM：

- 降低 `--n`，例如 `32768 -> 24576 -> 16384`。
- 或降低 `--batch`。

## Reproducibility

记录正式结果时保留整个输出目录，不要只拷 `summary.csv`。

至少保留：

```text
summary.csv
samples.csv
stress_continuous.log
run_meta.json
```

如果开了 Nsight Systems，也保留：

```text
nsys_continuous.nsys-rep
```
