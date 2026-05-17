# Agent Runbook

这份文档给新开的 agent 使用。目标是：在 10.16.180.101 上发起命令，通过免密 SSH 并发控制 10.16.180.101、10.16.180.102、10.16.180.103 做 GPU 烤机，同时由每台机器各自发现本机 BMC 并设置风扇。

## 关键结论

- 当前项目路径是 `/mnt/beegfs/personal/fdusc/gpu-fan-test`。
- 这个路径是共享盘，101/102/103 上路径完全一致。
- 多机入口是 `./run_multi_host_sweep.py`。
- 单机实际烤机入口是 `./fan_gpu_sweep.py`。
- 多机脚本只做 SSH 并发、输出目录分配、结果汇总，不写死风扇比例、烤机时长、负载参数。
- `./run_multi_host_sweep.py` 中 `--` 后面的参数会原样传给每台机器上的 `./fan_gpu_sweep.py`。
- 多机运行时不要统一转发 `S_TUI_BMC_URL`，否则三台机器可能误用同一个 BMC。
- `S_TUI_BMC_USERNAME`、`S_TUI_BMC_PASSWORD` 会从 101 侧转发到远端。
- 102/103 可能没有本地 `/home/fdusc/gpu-test/gpu_stress`，多机跑 `gpu_stress` 时优先传共享路径 `--stress-binary /mnt/beegfs/personal/fdusc/gpu-fan-test/bin/gpu_stress`。
- BMC telemetry 读取 timeout 已做容错：单个 BMC 样本失败不会中断 GPU 烤机。
- BMC fan control 失败仍然会中断，因为没设上风扇不能安全继续烤。

## 文件职责

| 文件 | 用途 |
| --- | --- |
| `run_multi_host_sweep.py` | 多机并发 wrapper，只负责 SSH 到 hosts 并运行 `fan_gpu_sweep.py` |
| `fan_gpu_sweep.py` | 单机风扇控制、GPU 压测、采样、summary 输出 |
| `bin/gpu_stress` | 共享盘上的 `gpu_stress`，用于 101/102/103 统一压测 |
| `README.md` | 项目完整背景、单机参数说明、数据字段说明 |
| `AGENT_RUNBOOK.md` | 新 agent 的最短操作手册 |

## 多机脚本语法

```bash
./run_multi_host_sweep.py \
  --hosts <host1,host2,host3> \
  --out-root <shared-output-root> \
  [wrapper options] \
  -- \
  [fan_gpu_sweep.py arguments]
```

重要规则：

- `--hosts` 是逗号分隔的 SSH host 列表。
- `--out-root` 是共享输出根目录。
- 每台机器写入 `<out-root>/<host>/`。
- `--` 前面是 wrapper 参数。
- `--` 后面是传给 `fan_gpu_sweep.py` 的参数。
- 不要把 `--out-dir` 放到 `--` 后面，wrapper 会为每台 host 自动生成独立 `--out-dir`。
- `--preview` 只打印远端将执行的 shell，不 SSH、不改风扇、不上负载。
- `--dry-run` 要放在 `--` 后面，这样会 SSH 到远端运行 `fan_gpu_sweep.py --dry-run`，但仍然不改风扇、不上负载。

## Wrapper 参数

| 参数 | 说明 |
| --- | --- |
| `--hosts 10.16.180.101,10.16.180.102,10.16.180.103` | 并发运行的目标机器 |
| `--out-root results/<name>` | 多机结果根目录 |
| `--ssh-option=-oBatchMode=yes` | 传给 SSH 的额外参数，可重复 |
| `--ssh-option=-oConnectTimeout=10` | SSH 连接超时时间 |
| `--project-dir /mnt/beegfs/personal/fdusc/gpu-fan-test` | 远端项目路径，默认就是脚本所在共享目录 |
| `--sweep-script ./fan_gpu_sweep.py` | 远端单机脚本路径，默认不用改 |
| `--python python3` | 远端 Python 命令，默认不用改 |
| `--env NAME=VALUE` | 显式传一个远端环境变量，可重复 |
| `--forward-env NAME` | 从本地环境转发变量，可重复 |
| `--preview` | 只预览远端命令，不实际执行 |

默认会转发：

```text
S_TUI_BMC_USERNAME
S_TUI_BMC_PASSWORD
S_TUI_BMC_VERIFY_TLS
```

默认不会转发：

```text
S_TUI_BMC_URL
```

## 标准操作流程

### 1. 进入项目目录

```bash
cd /mnt/beegfs/personal/fdusc/gpu-fan-test
```

### 2. 设置 BMC 账号

```bash
export S_TUI_BMC_USERNAME=admin
export S_TUI_BMC_PASSWORD=admin
```

不要在多机运行前 export `S_TUI_BMC_URL`。如果当前 shell 已经设置过，可以先清掉：

```bash
unset S_TUI_BMC_URL
```

### 3. 查看 wrapper 帮助

```bash
./run_multi_host_sweep.py --help
```

### 4. 预览远端命令

这一步不会 SSH，也不会改风扇。

```bash
./run_multi_host_sweep.py \
  --preview \
  --hosts 10.16.180.101,10.16.180.102,10.16.180.103 \
  --out-root results/preview \
  --ssh-option=-oBatchMode=yes \
  --ssh-option=-oConnectTimeout=10 \
  -- \
  --dry-run \
  --fan-duties 60 \
  --stress-binary /mnt/beegfs/personal/fdusc/gpu-fan-test/bin/gpu_stress \
  --stress-seconds 305 \
  --point-seconds 300 \
  --settle-seconds 0
```

### 5. 远端 dry-run

这一步会 SSH 到三台机器，但 `fan_gpu_sweep.py --dry-run` 不会改风扇、不会上 GPU 负载。

```bash
./run_multi_host_sweep.py \
  --hosts 10.16.180.101,10.16.180.102,10.16.180.103 \
  --out-root results/multi_host_dry_run \
  --ssh-option=-oBatchMode=yes \
  --ssh-option=-oConnectTimeout=10 \
  -- \
  --dry-run \
  --fan-duties 60 \
  --stress-kind gpu_stress \
  --stress-binary /mnt/beegfs/personal/fdusc/gpu-fan-test/bin/gpu_stress \
  --stress-seconds 305 \
  --point-seconds 300 \
  --settle-seconds 0
```

### 6. 正式多机烤机

下面是“60% 风扇、5 分钟、101/102/103 并发”的例子。实际风扇比例、时间、矩阵大小、安全线都可以改，全部是 `--` 后面的 `fan_gpu_sweep.py` 参数。

```bash
./run_multi_host_sweep.py \
  --hosts 10.16.180.101,10.16.180.102,10.16.180.103 \
  --out-root results/triple_60pct_5min_$(date +%Y%m%d_%H%M%S) \
  --ssh-option=-oBatchMode=yes \
  --ssh-option=-oConnectTimeout=10 \
  --ssh-option=-oServerAliveInterval=15 \
  --ssh-option=-oServerAliveCountMax=30 \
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

## 常改参数

| 目标 | 改哪个参数 | 示例 |
| --- | --- | --- |
| 改机器列表 | wrapper 的 `--hosts` | `--hosts 10.16.180.101,10.16.180.102` |
| 改风扇比例 | `fan_gpu_sweep.py` 的 `--fan-duties` | `--fan-duties 60` |
| 改为多档扫描 | `--fan-duties` | `--fan-duties 100,90,80,70,60` |
| 改每档测量时间 | `--point-seconds` | `--point-seconds 600` |
| 改压测总时长 | `--stress-seconds` | `--stress-seconds 605` |
| 改输出目录 | wrapper 的 `--out-root` | `--out-root results/my_run` |
| 改 GPU 保护温度 | `--max-gpu-temp` | `--max-gpu-temp 80` |
| 改显存/HBM 保护温度 | `--max-gpu-mem-temp` | `--max-gpu-mem-temp 90` |
| 改压测强度 | `--n`、`--batch` | `--n 32768 --batch 16` |

`continuous` 模式下，`--stress-seconds` 应覆盖完整测试时长。单档 5 分钟可以用 `--stress-seconds 305 --point-seconds 300 --settle-seconds 0`。

## 输出位置

假设 `--out-root results/triple_60pct_5min_20260517_161905`，输出结构是：

```text
results/triple_60pct_5min_20260517_161905/
  multi_host_summary.csv
  10.16.180.101/
    summary.csv
    samples.csv
    stress_continuous.log
    gpu_info.csv
    run_meta.json
  10.16.180.102/
    summary.csv
    samples.csv
    stress_continuous.log
    gpu_info.csv
    run_meta.json
  10.16.180.103/
    summary.csv
    samples.csv
    stress_continuous.log
    gpu_info.csv
    run_meta.json
```

优先看：

- `multi_host_summary.csv`：三台机器汇总。
- `<host>/summary.csv`：单台机器该次测试的汇总。
- `<host>/samples.csv`：单台机器每秒原始采样。
- `<host>/stress_continuous.log`：`gpu_stress` 输出，确认 TFLOPS 进度。

## 成功判断

正式结果至少看这些字段：

| 字段 | 期望 |
| --- | --- |
| `return_code` | wrapper 的 host 退出码，成功应为 `0` |
| `overtemp` | `0` |
| `max_gpu_temp_c` | 小于 `--max-gpu-temp` |
| `max_gpu_memory_temp_c` | 小于 `--max-gpu-mem-temp` |
| `avg_gpu_util_pct` | 接近 `100` |
| `avg_latest_tflops_sum` | 有值 |
| `avg_fan_rpm` | 有值，且随 fan duty 合理变化 |
| `sample_count` | 足够多；5 分钟测试通常应有几十到几百个样本 |

## 跑完后的状态检查

检查 101：

```bash
ssh -o BatchMode=yes -o ConnectTimeout=10 10.16.180.101 'pgrep -af "[g]pu_stress" || true; nvidia-smi --query-gpu=index,temperature.gpu,power.draw,utilization.gpu --format=csv,noheader,nounits'
```

检查 102：

```bash
ssh -o BatchMode=yes -o ConnectTimeout=10 10.16.180.102 'pgrep -af "[g]pu_stress" || true; nvidia-smi --query-gpu=index,temperature.gpu,power.draw,utilization.gpu --format=csv,noheader,nounits'
```

检查 103：

```bash
ssh -o BatchMode=yes -o ConnectTimeout=10 10.16.180.103 'pgrep -af "[g]pu_stress" || true; nvidia-smi --query-gpu=index,temperature.gpu,power.draw,utilization.gpu --format=csv,noheader,nounits'
```

如果 `pgrep` 没有输出，说明没有残留 `gpu_stress`。

## 手动恢复风扇

正常结束时脚本会按 `--final-fan auto` 恢复自动风扇。过温或中断时默认 `--overtemp-final-fan full`，即拉满风扇。

如果需要手动把某台机器改回 auto，在对应 host 上运行：

```bash
ssh -o BatchMode=yes -o ConnectTimeout=10 10.16.180.101 'cd /mnt/beegfs/personal/fdusc/gpu-fan-test && S_TUI_BMC_USERNAME=admin S_TUI_BMC_PASSWORD=admin python3 -c "from fan_gpu_sweep import create_inspur_bmc_session; s=create_inspur_bmc_session(\"\", \"admin\", \"admin\", False); s.set_auto(); print(\"auto_ok\", s.base_url)"'
```

如果需要手动把某台机器风扇拉满，把 `s.set_auto()` 改成 `s.set_manual(100)`。

## 常见问题

`read operation timed out`：

- BMC telemetry 读取 timeout 已经降级为样本缺失，不应再中断烤机。
- 如果 timeout 出现在风扇设置阶段，脚本会中断，这是安全策略，因为风扇没设成功不能继续烤。
- 再跑一次通常可恢复，BMC Web 有时会短暂拒绝连接或关闭连接。

102/103 找不到 `/home/fdusc/gpu-test/gpu_stress`：

- 多机运行时传 `--stress-binary /mnt/beegfs/personal/fdusc/gpu-fan-test/bin/gpu_stress`。
- 这个共享二进制已经在三台机器上验证可运行。

`nvidia-smi optional fields unavailable: pcie.replay_counter`：

- 这是正常 warning，表示当前驱动不支持这个可选字段。
- 脚本会自动去掉不可用字段继续采样。

`avg_latest_tflops_sum` 为空：

- 确认使用的是 `gpu_stress`，不是 `gpu_burn`。
- 确认 `stress_continuous.log` 里有 `GPU X progress: ... window=... TFLOPS`。
- 确认 `--report-interval` 小于 `--point-seconds`。

某台机器没有 summary：

- 看 wrapper 输出中该 host 的 return code。
- 看该 host 目录下是否生成 `run_meta.json` 和 `stress_continuous.log`。
- 先用同一条命令加 `--dry-run` 复查参数。

## 给新 agent 的最短检查清单

1. `cd /mnt/beegfs/personal/fdusc/gpu-fan-test`
2. `export S_TUI_BMC_USERNAME=admin`
3. `export S_TUI_BMC_PASSWORD=admin`
4. `unset S_TUI_BMC_URL`
5. 先跑 `./run_multi_host_sweep.py --preview ... -- ...`
6. 再跑 `./run_multi_host_sweep.py ... -- --dry-run ...`
7. 最后去掉 `--dry-run` 正式跑
8. 结束后看 `<out-root>/multi_host_summary.csv`
9. 确认 `overtemp=0`、`avg_gpu_util_pct` 接近 `100`、`avg_latest_tflops_sum` 有值
10. 用上面的状态检查命令确认没有残留 `gpu_stress`
