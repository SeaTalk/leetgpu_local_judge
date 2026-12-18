# LeetGPU Local

一个运行在 WSL 里的本地 LeetGPU 风格判题器，直接读取
`~/codes/leetgpu-challenges` 里的 147 道题，提供网页编辑、自动编译、正确性测试和性能评测。

不修改原 challenge 文件，判题产物放在 `local_judge/.runtime/`，不会提交到 git。

## 快速开始

```bash
cd ~/codes/leetgpu-challenges
./local_judge/run.sh
```

然后打开：

```text
http://localhost:8000
```

如果想让服务在后台运行（日志在 `local_judge/.runtime/server.log`）：

```bash
./local_judge/start.sh
# 停止后台服务
./local_judge/stop.sh
```

默认监听 `0.0.0.0:8000`，方便从 Windows 浏览器访问 WSL 服务。可用 `JUDGE_HOST`、
`JUDGE_PORT` 覆盖：

```bash
JUDGE_HOST=127.0.0.1 JUDGE_PORT=8123 ./local_judge/run.sh
```

如果 Windows 浏览器的系统代理拦截了 `localhost`，把 `localhost`（或 `127.0.0.1`）
加入代理绕行列表，或临时用无代理方式启动浏览器即可。

当前机器上已经建好虚拟环境 `/root/.venvs/leetgpu`。在新机器上需要先执行
`./local_judge/setup.sh` 重建环境。

## 当前环境

- WSL：Ubuntu 24.04
- GPU：NVIDIA GeForce RTX 5060 Ti 16 GB（`sm_120`）
- CUDA Toolkit：13.4，`/usr/local/cuda/bin/nvcc`
- PyTorch：2.15.0+cu134，Triton 3.9.0
- Web：FastAPI + Uvicorn，单进程、单判题 worker

apt 源已经改为国内镜像：

- Ubuntu：`https://mirrors.aliyun.com/ubuntu`
- NVIDIA CUDA：`https://developer.download.nvidia.cn/compute/cuda/repos/ubuntu2404/x86_64/`
- PyTorch wheel：`https://mirrors.aliyun.com/pytorch-wheels/cu134/`

## 功能

- 题目列表（Easy / Medium / Hard）、按名称或题号搜索。
- 题目描述直接来自各题目的 `challenge.html`，本地渲染 LaTeX（KaTeX）。
- 代码编辑器（CodeMirror），按语言做语法高亮，草稿自动保存在浏览器 localStorage。
- 代码补全：输入至少 2 个字符自动提示，输入 `torch.`、`triton.`、`tl.` 或 CUDA 的
  `threadIdx.` 等会显示成员补全；`Ctrl+Space` / `Alt+/` 手动触发，`Tab` / `Enter`
  选中，`Esc` 关闭。补全会避开注释和字符串。
- 补全词表位于 `static/autocomplete.js`，包含 C++/CUDA 关键字、CUDA API、Python
  内建名称、PyTorch 和 Triton 的常用模块成员；当前文件里出现的变量和函数名也会作为
  本地候选项。`import torch as th` 这类别名也支持。
- 参数签名提示：在 `torch.add(`、`torch.matmul(`、`tl.load(`、`triton.cdiv(` 等
  已知 API 调用内显示完整签名，并高亮当前参数；支持多行调用、嵌套调用、关键字参数和
  `import ... as ...` 别名。签名不会插入任何代码。
- 提交历史：每次 Run / Submit 结束后自动保存提交代码、正确性测试结果、性能数据和
  编译/运行日志，按 Submit / Run 筛选。历史弹窗可以查看历史代码和
  性能图表，也可以把历史代码重新载入编辑器。
- 语言标签：CUDA、PyTorch、Triton、JAX、CuTe、Mojo。当前本地真正可运行的是
  CUDA / PyTorch / Triton，其余标签会显示为不可用并说明原因。
- **Run**：编译/检查语法，运行 Example + 全部 functional tests，只验证正确性。
- **Submit**：在 Run 的基础上再运行 performance test，返回中位耗时。
- 结果面板：判定状态、通过数、编译耗时、总耗时、逐测试结果、最大误差、
  性能图表、编译日志和运行时输出。
- 首页在左侧题单上记录本地已通过（Submit Accepted）的题目。

## 判题流程

以题目目录中的 `challenge.py` 为准：

1. **编译/语法检查**
   - CUDA：`nvcc -O3 -std=c++17 --shared -Xcompiler -fPIC`
     编译成 `solution.so`，自动使用本机 GPU 的 `sm_120`，并设置 CUDA 运行时 rpath。
   - Python 系语言：用 `python -m py_compile` 做语法检查；
     Triton kernel 在首次运行时 JIT 编译。
2. **正确性测试**
   - 先运行 `generate_example_test()`，再运行 `generate_functional_test()` 返回的全部用例。
   - 对 expected / actual 分别做独立副本，用 `reference_impl` 生成参考结果。
   - PyTorch/Triton 调用提交中的 `solve`；CUDA 通过 ctypes 调用导出的 `solve`。
   - 比较所有 direction 为 `out` 或 `inout` 的张量：
     - 先检查形状、dtype、device；
     - 浮点用题目自己的 `atol` 和 `rtol` 做 `allclose`；
     - 整数做精确比较。
3. **性能测试**（仅 Submit，且正确性全部通过）
   - 生成一次 `generate_performance_test()`。
   - 2 次 warmup，15 次计时运行；每次运行前恢复输出/inout 缓冲并冲刷 L2
     （默认 128 MiB），计时范围是 `solve` 调用加设备同步。
   - 返回 median / mean / min / max 和每次运行的耗时。
4. **结果**
   - 状态：`accepted`、`wrong_answer`、`compile_error`、`runtime_error`、
     `time_limit_exceeded`、`out_of_memory`、`internal_error`。
   - 运行日志、编译日志、逐测试错误都会返回给前端。
5. **历史**
   - 每次 Run / Submit 完成（包括编译错误、运行错误和超时）后，把代码和完整结果写入
     `local_judge/.runtime/history/history.sqlite3`。
   - 历史库独立于 `.runtime/jobs/` 的临时编译产物和保留策略，服务重启后仍然可用。

## 提交历史

在编辑区工具栏点击 **History** 按钮打开当前题目的历史记录：

- 默认列出该题全部 Run / Submit 记录，可按 Submit / Run 筛选。
- 每条记录保存提交时的完整代码、verdict、逐测试结果、性能测试数据和日志。
- 选中记录后可查看代码、正确性测试和性能图表，并通过 **Use this code** 把历史代码
  载入编辑器；如果记录属于其他语言，会同时切换到对应语言。
- 历史数据保存在 `local_judge/.runtime/history/history.sqlite3`，为本地 SQLite 文件。
- 每次 Run 和 Submit 都会记录，不仅限于 Submit；编译失败和运行失败的记录也会保存。
- 当前历史库不自动清理，旧记录会一直保留。

## 签名数据

静态补全数据在 `static/autocomplete.js`，参数签名在 `static/signatures.js`。签名文件由
`generate_signatures.py` 生成，来源依次为：

1. `inspect.signature`；
2. PyTorch 内置函数的 docstring 签名行；
3. 已安装 PyTorch 的 `.pyi` 类型存根。

升级 PyTorch 或 Triton 后可重新生成：

```bash
/root/.venvs/leetgpu/bin/python local_judge/generate_signatures.py
```

## 可配置项

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `JUDGE_HOST` | `0.0.0.0` | Uvicorn 监听地址 |
| `JUDGE_PORT` | `8000` | Uvicorn 端口 |
| `JUDGE_PYTHON` | `/root/.venvs/leetgpu/bin/python` | 判题使用的 Python |
| `JUDGE_RUN_TIMEOUT` | `240` | 单次判题（测试 + 性能）总超时，秒 |
| `JUDGE_COMPILE_TIMEOUT` | `120` | 编译超时，秒 |
| `JUDGE_BENCH_RUNS` | `15` | 计时次数 |
| `JUDGE_BENCH_WARMUPS` | `2` | warmup 次数 |
| `JUDGE_L2_FLUSH_MB` | `128` | 每次计时前的 L2 冲刷缓冲大小 |
| `JUDGE_LOG_LEVEL` | `INFO` | 服务日志级别 |

## API

- `GET /api/meta`：GPU/CUDA/PyTorch 信息、语言可用性、限制。
- `GET /api/challenges`：题目摘要列表。
- `GET /api/challenges/{id}`：题目描述、所有语言 starter、可用性。
- `POST /api/submissions`：提交，body 为
  `{ "challenge_id": 1, "language": "cuda", "code": "...", "mode": "run" | "submit" }`。
  返回 202 和 job 对象。
- `GET /api/submissions/{job_id}`：轮询状态、进度、测试结果、日志。
- `GET /api/submissions`：最近 20 个任务摘要（内存中的当前服务进程记录）。
- `GET /api/history`：历史记录摘要，支持 `challenge_id`、`mode`、`language`、
  `limit`、`offset` 查询参数。
- `GET /api/history/{job_id}`：单条历史详情，包含完整代码、测试结果和性能数据。
- `GET /api/health`：健康检查。

## 从零安装依赖

本机已经执行过以下步骤。要在新的 WSL 环境重建：

1. 切换 apt 源为国内镜像（Ubuntu 用阿里云，NVIDIA CUDA 用 NVIDIA 中国域名）。
2. 安装最小 CUDA 编译工具链：

   ```bash
   sudo apt-get update
   sudo apt-get install -y --no-install-recommends \
     cuda-nvcc-13-4 cuda-cudart-dev-13-4 g++ python3-pip python3-venv python3-dev
   ```

   `nvcc` 位于 `/usr/local/cuda/bin`，可以加到 `PATH`，不安装 Windows 显卡驱动。
3. 建虚拟环境并安装 PyTorch/Web 依赖：

   ```bash
   ./local_judge/setup.sh
   ```

   `setup.sh` 会先用 pip 安装 `uv`，再用 uv 并行下载 PyTorch/CUDA wheel；
   比直接用 pip 下载多 GB 的 CUDA 运行库快很多。

## 已知限制

- 这是单用户本地工具，**不是安全沙箱**。提交的代码、编译出的 `.so` 都以当前 WSL
  用户（这里是 root）的权限运行，请只运行自己信任的代码。
- JAX、CuTe、Mojo 目前只有 starter 展示，本地判题后端未实现。
- 代码按约定直接传入测试张量；不会静态检查 “禁止外部库” 等题目要求。
- 题目要求的 performance 测试会真实占用显存，性能测试的时间也包含在总超时内。
- 代码补全目前是静态词表、当前文件标识符和常见模块成员补全，不做类型推断；例如
  任意张量变量 `x.` 后不会猜测 Tensor 方法。
- 参数签名提示只覆盖已生成签名的 `torch.*`、`triton.*`、`tl.*` API；任意张量变量的
  方法签名和版本相关的重载签名暂不支持。
- 提交历史从该功能启用后开始写入；`.runtime/jobs/` 中已存在的旧任务目录不会自动导入。
- 实时任务状态保存在内存中，重启服务后 `/api/submissions` 中的 job 列表会丢失；服务
  启动时会清理 `.runtime/jobs/`，只保留最近 100 个任务的编译产物和日志。提交历史则
  保存在 SQLite 中，不随重启丢失。
- 同一时刻只运行一个任务，其他提交排队。

## 第三方资源

- CodeMirror 5.65.16（MIT）及 `show-hint` addon，已放在 `static/vendor/codemirror/`。
- KaTeX 0.16.22（MIT），已放在 `static/vendor/katex/`。

两者的 LICENSE 文件随 vendor 目录一起保留。
