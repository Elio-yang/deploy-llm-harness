# Grace Hopper deployment

The default [launcher](serve.sh) uses an ARM64 build of llama.cpp b13368 for SM90 with CUDA 13.5. It keeps the large n-gram table resident in pinned Grace LPDDR. Hopper HBM holds the repeating layers, routed experts, FP16 attention cache and indexer. CUDA managed allocations are off in this profile.

## Run and inspect

Prepare the Q8 model, web assets and native server as described in the [root guide](../README.md). On a dedicated GH200 with GPU 0 available, run from the repository root.

```bash
./gh200/trial.sh start
./gh200/trial.sh status
python3 tools/check_server.py
# Only when both slots are free
python3 -B gh200/verify_live.py --assets runtime/llama-ui-yang/gh200
python3 tools/check_server.py --probe
```

The detached server uses tmux `qwen4-gh01` and loopback port 8080. It has no automatic restart after reboot. Both outputs go to `/dev/null`. Use the status and health checks to inspect startup. For a controlled shutdown, wait for both slots to go idle and use `./gh200/trial.sh stop`.

The launcher checks GPU visibility, compute PIDs, partitioning, utilization, free GPU memory and port availability. These checks do not reserve hardware. The reference expects one unpartitioned GH200 with more than 97,000 MiB initially free. The default recipe is `grace 1048576 2 f16 8 512`, ordered by placement, tokens per slot, parallel slots, cache type, inference threads and microbatch size.

## Measurements

The figures below came from the original GH200 deployment. The short-prompt rates depend on the hardware, weights and input length.

| Table placement at 32K | Warm decode, tokens/s | Peak GPU MiB |
|---|---:|---:|
| Resident on Grace | 181.9 | 38,725 |
| On Hopper | 181.2 | 59,477 |
| GPU with CUDA managed allocations | 181.1 | 59,481 |

The single-slot trials used matching 589-token prompts, FP16 cache, 64 threads and reasoning off. Keeping the table on Grace freed about 20.3 GiB of HBM. A separate [CUDA probe](probe.cu) measured repeated reads of 512 MiB at 3,655 GB/s in HBM and 313 GB/s from pinned host pages. This probe does not establish how many bytes the model transfers over NVLink-C2C.

| Profile with two 1M windows | Single, reasoning off | Pair, reasoning off | Pair, xhigh |
|---|---:|---:|---:|
| 64-thread x86 CPU | 10.62 | 10.92 | 10.43 |
| GH200, Grace table, FP16 cache, 8 threads | 178.2 | 141.8 | 143.0 |

Rates are decode tokens per second **per request** on the short synthetic comparison. Peak GPU usage for the deployed short trial was 91,979 MiB. Two near-limit prompts of 1,047,567 and 1,047,568 tokens both returned the correct synthetic identifier. Most prefill work ran sequentially. The requests finished in about 244 and 469 seconds. This exercise did not measure coding quality at that length or establish simultaneous residency of two full histories.

## Reproduce the comparison

Stop the live trial first. Each benchmark owns a separate server process, enables diagnostics only for the synthetic test and writes under ignored `gh200/logs/`. Use a fresh run label each time. Keep clients disconnected while collecting diagnostics.

```bash
cd gh200
python3 -B bench.py grace32:grace:32768:1 hbm32:hbm:32768:1 managed32:managed:32768:1
python3 -B bench.py full:grace:1048576:2:f16:8:512:extra
python3 -B summary.py
```

For a running idle trial, the following check uses an isolated Firefox context, synthetic prompts and an in-memory browser profile. Install Playwright and its Firefox browser in a test environment. The test inspects the terminal sidebar control without opening a shell.

```bash
python3 -B check_ui.py --welcome --history
```
