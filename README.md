# ESP Batch Flash

[![PyPI](https://img.shields.io/pypi/v/esp-batch-flash.svg)](https://pypi.org/project/esp-batch-flash/)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

[中文快速上手](#zh) · [完整操作手册](docs/station.zh-CN.md) · [Desktop station](#desktop) · [USB programming](#usb) · [CLI](#cli) · [Website](https://leeebo.github.io/esp-batch-flash/)

Program multiple ESP devices from an ESP-IDF build, or use the desktop station to manage packages, production lots and inspection results. The desktop interface is in Chinese.

| What you want to do | Where to start | Device access |
| --- | --- | --- |
| Try a batch without boards | `esp-batch-station` → 仿真看板 | Eight simulated slots |
| Rehearse a CLI run | `esp-batch-flash --mock` | Synthetic ports |
| Program a build on selected serial ports | `esp-batch-flash --flash-args … --ports …` | Writes to real devices |
| Program and verify provisioned ESP32-P4 camera boards | `esp-batch-station` → 实机烧录 | Linux only, local configuration and explicit confirmation required |

<a id="desktop"></a>
## Install and try the desktop station

These instructions target the **0.3.0 source tree**. From a checkout containing this README, use a virtual environment with Python 3.10 or later and Tk. On Linux, Tk may be a separate package such as `python3-tk`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ".[station,vision]"
esp-batch-flash --mock --mock-ports 3 --no-progress
esp-batch-station --root ./practice ui
```

On Windows, activate the environment with `.venv\Scripts\Activate.ps1` in PowerShell. The simulator and CLI mock require no firmware, external board checkout or USB connection.

1. **First launch.** Set a local administrator password of 8–256 characters, or cancel to continue as an operator. There is no default password. Use **管理员登录** to finish setup later. A service started with `ESP_BATCH_ADMIN_KEY` uses that environment value instead.
2. **Simulate a lot.** Open **仿真看板**, select `DEMO`, enter an operator ID, click **开始接入**, then **填满空位**. A new workspace targets eight passing units with a maximum of 16 attempts.
3. **Review results.** Under **流水与异常**, select a run to export the lot to Excel or export filtered rows to CSV. **事件追溯** records blocked admissions and failure decisions. Runs identify their source as `SIM` or `USB`.
4. **Resume work.** Reopen the same `--root` directory. It holds the SQLite archive, local login verifier, package bytes, limits and reports. Use a private directory outside your checkout for production. Only one service can own it at a time.

### Packages and version selection

Create a sample delivery and inspect its manifest without starting a job. Choose a new filename for each output.

```sh
esp-batch-station example sample.zip --version 1.0.0
esp-batch-station preview sample.zip
esp-batch-station example candidate.zip --version 1.1.0
esp-batch-station preview candidate.zip --against sample.zip
```

For your own build, use **生产包与批次 → 工程组包** or `esp-batch-station pack recipe.json delivery.zip`. The [recipe examples and schemas](esp_batch_flash/station/formats/) cover image layout, resources and test settings. Recipe paths are relative to the recipe. An ESP-IDF build directory uses `flasher_args.json`. The original CLI reads the separate `flash_args` file.

Use **预览与导入** to inspect a ZIP. Check the board, version, outer delivery SHA-256 and inner target SHA-256 against an independent release record. Import registers a candidate. To rehearse it, select **审批候选 → 选择 / 回退 → 用所选版本建批**. These approvals apply to simulation only. An existing lot keeps its original target.

<a id="usb"></a>
## Linux USB programming

The USB station is intended for **already provisioned 16 MiB ESP32-P4 boards** with a compatible partition table, matching Base or Standard resources, a running EV-MUX v4 application and UVC video. It cannot provision blank boards or install a filesystem. Firmware, models, deployment profiles, credentials and unit records are excluded from this repository.

| Board identifier | Connections required |
| --- | --- |
| `ESP32_P4X_EYE` | Connect both application USB and USB Serial/JTAG (USJ). The station pairs them by MAC. |
| `EQUES_EQ5M` | Connect application USB-OTG. The same physical USB path switches to ROM download mode. |

**Prepare the workstation.** Install `esptool==5.7.0` in the station environment, plus Node.js, the ESP-VISION device CLI, `fuser`, `findmnt`, `udisksctl`, `stdbuf` and `v4l2-ctl`. Import the trusted delivery and place the independently verified [hardware configuration](docs/station.zh-CN.md#hardware-config) in the workspace. Restart the station. Only configured targets appear in the real programming selector.

1. Sign in as administrator. Close serial monitors and camera viewers. Leave only the board's Flash volume mounted. Unmount any SD volume first.
2. Open **实机烧录**, choose a package and enter an operator ID, an `HW-` lot name, a pass target and an attempt limit. Click **开启 USB 识别**. Connecting a board does not start programming.
3. Select one row for **单台抓图** to check the camera without writing Flash. For a batch, Ctrl-select up to eight boards of the same type, subject to the configured parallelism and remaining quota.
4. Click **核对并烧录…** and check the device identities, ports, board, firmware and digests. Confirmation expires after 120 seconds. The station checks resources, unmounts Flash and verifies the selected group before writing.
5. Keep the boards connected until every row has a terminal result. The station writes the bootloader at `0x2000`, partition table at `0x8000` and app at `0x10000`. It reads back all three images and checks protected data partitions before resetting. It then verifies re-enumeration, video and the running firmware version.

**What a pass means.** The video check requests 640 × 480 MJPEG at 20 fps, skips eight frames and requires at least three pixel changes across 32 decoded frames. Preview pixels stay in memory. Orientation, tracking quality and sustained frame rate require separate inspection.

**If a job fails.** Review the run and its events before authorizing **返修** in the same lot. An interrupted write can leave a partially programmed board. There is no automatic rollback or fallback to a different port. A device stuck in ROM needs recovery before it can rejoin the desktop workflow.

<a id="cli"></a>
## Original command-line flasher

Install the standalone CLI with `python -m pip install esp-batch-flash`, or use the source installation above. The CLI has its own port selection and logs. Desktop permissions, hardware profiles and quotas do not apply.

**Without `--mock`, these commands write to hardware.** Omitting both `--ports` and `--interactive` can target every detected port. Replace the example paths with the verified build and ports for your boards.

```sh
esp-batch-flash --flash-args build/flash_args --ports /dev/ttyUSB0,/dev/ttyUSB1
esp-batch-flash --flash-args build/flash_args --ports COM3,COM4
esp-batch-flash --flash-args build/flash_args --interactive
```

| Options | Behavior |
| --- | --- |
| `--flash-args` | Explicit ESP-IDF argument file. Otherwise searches the working directory, its build directory and nested directories. |
| `--ports`, `--interactive` | Exact comma-separated port names or an interactive selection. Duplicate or missing requested ports abort the run. |
| `--chip`, `--baud`, `--max-parallel` | Defaults are `auto`, 1,152,000 baud and 20 concurrent CLI tasks. |
| `--bin OFFSET:FILE`, `--scan-bins` | Append an image or choose additional local binaries. Missing, empty or overlapping images fail preflight. |
| `--mock`, `--mock-ports`, `--no-progress` | Simulate ports, choose the mock count or suppress progress bars. |
| `--timeout`, `--lot`, `--log-dir` | Default per-device timeout is 600 seconds. Inspect `log/<lot>/<run-id>/events.jsonl` for terminal results and the summary. |

## Development and verification

```sh
python -m pip install pytest jsonschema
python -m pytest -q tests
```

With the desktop extras and an isolated graphical display, set `ESP_BATCH_TEST_UI=1` to include Tk interaction tests. The suite uses synthetic devices and frames. Run separate hardware acceptance on the intended fixture before production use.

<a id="zh"></a>
## 中文快速上手

从包含本文件的源码目录安装。桌面界面需要 Tk，实机模式需要单独配置 Linux 工位。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ".[station,vision]"
esp-batch-station --root ./practice ui
```

- **首次登录**。没有默认密码。首次启动可设置管理员口令，取消后可在右上角「管理员登录」重新设置。再次打开时沿用同一个工作目录。
- **离线试跑**。进入「仿真看板」，选择 DEMO，点击「开始接入 → 填满空位」。命令行离线试跑用 `esp-batch-flash --mock`。原 CLI 不带 `--mock` 时可能写入所有检测到的端口。
- **选择固件**。在「生产包与批次 → 预览与导入」选择交付 ZIP，核对板型、版本和两层摘要。导入和仿真审批不会自动开通实机写入。公开仓库不附带生产包或工位私有配置。
- **连接设备**。P4X-EYE 同时接应用 USB 和 USJ 下载口，EQ5M 接 USB-OTG。仅支持已有匹配资源和分区的设备。登录后进入「实机烧录」，选择已配置的包，点击「开启 USB 识别」。可先选一台点「单台抓图」。
- **开始批量烧录**。按 Ctrl 多选同板型设备，核对批次、操作员、目标和上限，再点「核对并烧录…」。插线不会自动写入。等待所有设备完成回读、复位和图像检查后再拔线。
- **追溯与导出**。「流水与异常」中 USB 表示实机，SIM 表示仿真。可按批次导出 Excel，失败件处置后可在原批次返修。

[中文操作手册](docs/station.zh-CN.md) · [配方与 JSON Schema](esp_batch_flash/station/formats/) · [Apache 2.0 License](LICENSE)
