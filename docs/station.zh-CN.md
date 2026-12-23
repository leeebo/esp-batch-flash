# ESP Batch Flash 桌面工位

## 启动与仿真试跑

从本分支源码安装。桌面需要 Python 的 Tk 支持。Linux 发行版通常单独提供 python3-tk。报表依赖 openpyxl，合成图像依赖 Pillow。纯命令行用户可以只装基础包。

```sh
python -m pip install ".[station,vision]"
esp-batch-flash --mock --no-progress
esp-batch-station --root ./practice ui
```

「仿真看板」不访问硬件。实机操作限已配置生产包的 Linux 工位，详见下方「实机烧录」。旧命令 `esp-batch-flash` 保留原有硬件路径，离线运行务必带 `--mock`。工位和旧 CLI 不共享授权、数据库或额度。

1. 新目录内置 DEMO 批次，目标 8 台，最多启动 16 次。填操作员代号，点「开始接入」。留空 MAC 会生成本地模拟身份。可输入 12 位十六进制或冒号分隔的模拟 MAC，并选填 SN。请勿输入真实设备信息。
2. 在「故障注入」选「回读失败」，点击 S1 插入。改回「正常」，点「填满空位」。批量插入会自动生成身份并忽略手填 SN。可在执行时拔出一台。空位不计失败。
3. 查看「流水与异常」，双击行查看摘要、时间、工位和处置。在「事件追溯」检查身份冲突或执行结果。失败件进入 HOLD，不能自动继续。管理员选择失败流水、点「返修」并记入原因。保留原工位或拔出后以相同 MAC、SN 换口插入，再点「重试」。重试使用同一批次、同一版本，生成新流水，原失败保留。
4. 「暂停接入」允许已启动任务结束。清空工位再切批。管理员可结束已暂停且无在途任务的批次。结束不可撤销，需先处理待返修件。重新打开相同目录不会重置额度。
5. 选择某条流水，点「Excel」导出所在批次的完整工作簿，包含批次统计、生产流水、异常和事件。CSV 只导出所选批次内符合搜索文本的流水。导出路径在完成提示中显示。双击事件可查看 UVC 各模式的帧数、变化次数与最大帧大小。

## 实机烧录

此模式限已配置的 Linux 本机。先登录管理员，点击「实机烧录」。首次启动没有预设密码。设备识别默认关闭，只有确认具体清单才会触发真实写入。仿真审批和实机授权相互独立。「生产包与批次」内「实机包」显示「可选」的版本可直接在实机页选择。

1. 选择生产包，填写操作员，选择已有实机批次或保留自动生成的 HW- 批次名。首次确认时锁定目标、启动上限和包摘要。每次可选择同板型的一至八台，受启动时并行度和剩余额度限制。
2. P4X-EYE 需连接应用 USB 和 USJ 下载 USB。EQ5M 仅支持已确认的 EQUES_EQ5M，通过同一个 USB-OTG 接口切换下载模式。应用口需支持 EV-MUX v4 并暴露 UVC 视频节点。请关闭串口监视器、视频流和文件管理器中的占用，卸载 SD，仅保留设备的 Flash 磁盘挂载。设备必须已有匹配的分区表、Base 或 Standard 资源和可启动的应用。空片、仅有 ROM 接口或需安装资源的设备不适用。
3. 点击「开启 USB 识别」。列表定期读取系统 USB 信息，不自动打开串口。用 Ctrl 多选同板型设备。可先选一台点「单台抓图」，只检查视频，不烧录、不占用批次数量。停止识别后可清掉预览。
4. 点击「核对并烧录…」，检查 MAC、端口、板型、版本和两层摘要。取消不会写入，确认在 120 秒后失效。确认后程序预留名额，校验已挂载资源，安全卸载目标 Flash 磁盘，进入下载模式。全组身份、16 MiB 容量、修订范围、安全状态、现有分区表和保护区均通过才写入。写入地址为 0x2000、0x8000 和 0x10000。不全擦，不刷文件系统，不写 SD。
5. 各段逐字节回读后，比较非应用分区在写入前和复位前的校验值。全组通过后复位，等待同一 USB 路径和身份重新上线。按 640×480 MJPEG 请求 20 fps，跳过 8 帧，解码 32 帧并要求至少 3 次像素变化。最后核对固件版本。抓图验收不判断方向、帧率达标或人脸叠加。图像不写入档案或 Excel。
6. 「流水与异常」中 USB 表示实机，SIM 表示仿真。失败件先查日志和故障，管理员登记「返修」后回到原实机批次重新选择并确认。写入阶段断开可能产生部分写入，不会自动回滚。若停留在 ROM，先人工确认设备是否可安全恢复到应用模式，不要换选其他设备尝试。完成后导出 Excel，再结批。

<a id="hardware-config"></a>
### 实机工位配置

实机工位使用 Python 3.10 或更高版本、Tk、Pillow、openpyxl 和 `esptool==5.7.0`。主机需提供 Node、ESP-VISION 插件的设备 CLI、`v4l2-ctl`、`fuser`、`findmnt`、`udisksctl` 和 `stdbuf`。在安装桌面依赖的同一个虚拟环境中执行以下命令可检查 Python 依赖。

```sh
python -m pip install "esptool==5.7.0"
python -m pip check
```

由部署人员在 `--root` 指定的私有目录中创建 `hardware.json`，文件权限设为 0600。以下内容只演示字段结构，所有占位符均需替换。只有 Base 清单的站点可保留空的 `standard` 数组。

```json
{
  "node": "/path/to/node",
  "cli": "/path/to/cli/device-cli.mjs",
  "profiles": {
    "<target-sha256>": {
      "board": "ESP32_P4X_EYE",
      "digest": "<delivery-sha256>",
      "firmware": "<application-version>",
      "standard": []
    }
  }
}
```

- `node` 和 `cli` 必须指向可信本地工具的绝对路径。不要从生产包读取或运行主机程序。
- 用 `esp-batch-station preview delivery.zip` 查看候选信息。对照独立发布记录，将内层目标的完整 `target` 用作配置键，将外层交付的完整 `digest` 填入对应字段。两者均为 64 位小写十六进制。填写 `manifest.board` 和 `manifest.firmware.version`，后者可能不同于交付版本。
- 仅支持已核对的单层 `new` 模式三段包。要验收已预装 Standard 的设备，必须用单独核验过的完整清单 `files` 数组填充 `standard`。每项包含 `path`、`bytes` 和 `sha256`，必须包含 `/flash/ces/caps.json`。
- 在「生产包与批次」导入相同的交付 ZIP。重新启动服务读取配置，在「实机烧录」下拉框检查可选版本。配置不会随 ZIP 自动导入。
- 日志保存在工作目录的 `hardware-runs/`。请保护本机目录及工具链，勿将设备身份、口令校验文件、生产包、配置或日志加入仓库。

## 权限与数据

默认是操作员。本机桌面第一次启动可设置 8 至 256 个字符的管理员口令。口令校验值和随机盐写入工作目录的 admin.key，权限为 0600。取消后可点击「管理员登录」重新设置。已有环境变量 ESP_BATCH_ADMIN_KEY 时优先使用该临时口令。独立服务不接受远程初始化。临时口令也可在受控终端设置。

```sh
# Bash
read -rs -p '管理口令 ' ESP_BATCH_ADMIN_KEY
export ESP_BATCH_ADMIN_KEY
esp-batch-station --root ./practice ui
unset ESP_BATCH_ADMIN_KEY
```

以独立服务模式运行时，只在服务进程设置口令。服务端限制导入、审批、版本选择、试产、建批、结批、处置、原包导出和数据库备份。界面中的操作员代号用于记录，不提供个人身份认证。本工具假定本机账号、环境变量、目录和调用方可信。能控制进程或写数据库的用户也能改变策略。不要把此接口转发到网络。

- 合格数按批次和 MAC 去重。启动前原子预留名额，达到目标时停止接入。硬上限包含失败、中断和重试。失败释放合格名额，不退还启动次数。
- 同一 MAC 只绑定一次 SN，未填写时也固定为空。SN 不区分大小写，不随返修或报废释放。重复接入、错板、未知工位、绑定冲突、基础版本不符和超限都会被拦截。拔出再插入才算新的一次接入。
- 已合格件也可用「隔离」登记复查。管理员可「解除」或「报废」。可交付数排除隔离和报废件，合格流水仍保留。返修放行只对原失败和同一批次有效。关闭界面或重连不会自动放行。
- 单目录仅允许一个服务实例。数据库保存原始 ZIP、批次、SN 绑定、执行和处置记录。异常退出后 RUNNING 转为 INTERRUPTED 并隔离。管理员可通过 `snapshot` 热备份，在停止服务后把快照复制为新空目录中的 `archive.db` 恢复。不要单独复制运行中数据库的主文件。数据库、备份、报表与交付包都应保存在受控目录，禁止加入版本库。

## 组包、验收与版本回退

```sh
esp-batch-station example sample.zip --version 1.1.0
esp-batch-station example camera.zip --ces
esp-batch-station preview camera.zip
```

「工程组包」支持合并镜像及 bootloader、partition-table、app 三段镜像。选择基准 ZIP 时生成含完整依赖链的新交付。也可用本地 JSON 配方构建。以下示例仅生成合成数据，示例提交号不代表真实构建。

```sh
python -c "from pathlib import Path; Path('sample.bin').write_bytes(b'synthetic')"
cat > recipe.json <<'JSON'
{
  "board": "LAB", "project": "demo", "chip": "esp32c3", "capacity": 4194304,
  "version": "1.0.0", "firmware": "1.0.0", "notes": "offline example",
  "source": "0000000000000000000000000000000000000000",
  "images": {"merged": [0, "sample.bin"]}
}
JSON
esp-batch-station pack recipe.json lab.zip
```

配方路径相对 JSON 文件。三段镜像的偏移分别允许 0、4096 或 8192，32768，65536，单位为字节。ZIP 清单锁定文件名、角色、地址范围、大小及 SHA-256。限制为 8 层、总计 128 MiB、单成员 32 MiB。包内不能安装主机插件或改变授权。只接收可信来源的本地文件。

1. 对照独立发布记录核验板型、交付版本、外层 ZIP 和内层目标的完整 SHA-256。摘要可验证一致性，无法证明发布者身份。预览和入库之间会再次校验。相同板型、工程、版本只对应一份交付，同一目标不能重新绑定不同交付。
2. 导入后只登记候选。可输入新批次名，选择「单台试产」，绑定唯一模拟 MAC，限一次启动。仿真试产成功不会自动审批。管理员核对后先「审批候选」，再「选择 / 回退」，设置目标和上限并建批。审批仅对仿真有效。
3. 批次始终使用创建时的交付版本和两层摘要。回退时选择已审批旧版本，重新建批。旧批次不变，不会自动降级已处理设备。升级链必须与同一档案的最近合格目标匹配，导入 ZIP 不会补造设备历史。
4. 通用格式为 `esp-batch-flash.delivery/1` 和 `esp-batch-flash.package/1`。旧格式 `esp-vision.factory/1`、`esp-vision.factory/2`、`esp-vision.delivery/1` 提供结构与摘要核对、入库和原字节导出，不做厂商固件认证，不能启动工位。缺少可选依赖或未知适配器、接口版本、测试能力时仅允许预览和归档。

### 四种工程模式

桌面「工程组包」和 CLI 共用一套组包逻辑。在界面下拉框选择模式，填写板型、芯片、容量、工程、交付版本、固件版本、40 位源码提交及说明。升级还要粘贴从独立发布记录核对过的**基础目标 SHA-256**，再选原 ZIP。使用 CLI 时，配方写入同一个 `baseTarget`，并传 `--base old.zip`。不要把外层交付摘要当作目标摘要。

| 模式 | 界面入口 | JSON 配方字段与限制 |
| --- | --- | --- |
| new | IDF 构建目录、三段镜像或合并镜像 | `"build":"build"` 或 `images`，无需基础包 |
| app | 应用或资源更新 | `"app":"update.bin"`，继承已锁定三段包的引导程序、分区表和资源 |
| resources | 应用或资源更新 | 继承所有固件及其源码标识，可单独更新资源、脚本、模型或验收参数 |
| repair | IDF 构建目录、三段镜像或合并镜像 | 完整提供目标镜像，保留原板型、布局和基础链，可一并更新资源 |

- 选择 IDF 构建目录时，读取 `flasher_args.json` 的芯片、Flash 容量、`flash_files` 和各镜像条目。当前三段配置支持分区表 0x8000、factory 应用 0x10000 的未加密布局，检查分区边界、重叠、表校验和、应用描述中的版本与工程、芯片 ID、修订范围及镜像摘要。额外分区镜像、缺少校验和或未知布局将被拒绝。合并镜像作为不透明字节，仅验证地址、摘要和总容量，不能用于单应用替换。板型名来自配方，无法从二进制证明实物板型。
- 用「资源映射」选择 JSON 文件，例如 `{"/flash/main.py":"demo.py","/flash/models/sample.dat":"sample.dat"}`。源文件相对映射文件。CLI 直接将上述对象作为配方的 `resources` 字段，路径相对配方。脚本和模型只作为数据保管，不在主机上运行。增量更新保留未列出的资源，不允许删除。先模拟写入数据并回读，最后发布启动脚本。
- 勾选 CES 或设置 `"ces":true` 使用合成图像验收。点击「测试配置」或配置 `"checks":"checks.json"`。示例为 `{"frames":5,"changes":3,"maxBytes":49152}`。这些参数只影响图像验收，通用模拟仍执行镜像校验。
- 随包的 `esp_batch_flash/station/formats/` 提供四份 JSON Schema 和三份示例。可通过 `python -c "import pathlib, esp_batch_flash.station as s; print(pathlib.Path(s.__file__).parent / 'formats')"` 定位。Schema 用于静态结构检查，内容摘要和跨文件约束由后端复核。
- 格式依据包括 Espressif 的[固件镜像格式](https://docs.espressif.com/projects/esptool/en/latest/esp32/advanced-topics/firmware-image-format.html)、[应用描述](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-reference/system/app_image_format.html)和[分区表说明](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-guides/partition-tables.html)。

### 工位进度与版本核对

每张工位卡分别显示阶段、百分比和终态。进度按模拟步骤分配，只有后端返回 PASS 才计合格。框内颜色条和移动圆点来自 Pillow 解码后的合成 MJPEG，仅显示当前缩略图。拔出后清除。图片不写入数据库、事件、Excel、CSV 或备份。

双击流水可查看批次、工位、拓扑、ROM 与应用端口、模拟芯片修订、Flash 字节数、PSRAM 字节数、升级前固件、目标固件、重新枚举后确认的固件、计划测试项和执行阶段。升级前版本取自通过回读核验的基础链，初始值 blank 表示模拟空片。失败时未确认的后续观测留空。PSRAM 只在合成相机配置上模拟，不代表真实器件容量。Excel 与 CSV 采用同一行记录，历史库自动增加观测表，旧流水不补造结果。

「预览与导入」会查找同一板型和工程的当前选择，显示两层摘要、固件、基础包、镜像偏移与内容、资源和测试配置差异。已入库时选中一行，点「版本差异」或双击。未设置当前版本时，列表按新增内容展示。命令行也能直接比较两个本地文件。

```sh
esp-batch-station preview candidate.zip --against current.zip
```

### 旧包的隔离试运行

标有「旧包 · 仅归档」的候选不能审批或创建试产工单。管理员可以选择「旧包试运行」，输入独立发布记录中的交付摘要，确认目标摘要与板型。也可通过 CLI 显式传入三个核对值。

```sh
esp-batch-station legacy-check old.zip --digest "$DELIVERY_SHA256" --target "$PACKAGE_SHA256" --board "$BOARD"
```

单独的全新旧生产包用同一摘要作为 digest 与 target。增量包必须提供完整交付链。试运行复核来源、基础关系、文件摘要、设备布局、固件描述、分区表、修订区间和测试声明，仅在临时内存映射中演练镜像写入和回读。输出逐层版本、源码提交、目标及基础摘要、校验条数和测试摘要。它不运行包内脚本或模型，不创建工位流水，不消耗额度，不签发授权，也不转换或修改原件。布局不受支持或校验失败时仍禁止执行。

### 自定义仿真工装

Python 集成可向 `Station(..., fixture=Fixture(paths, source))` 传入离线工装。导入路径分别为 `esp_batch_flash.station.engine` 和 `esp_batch_flash.station.fixture`。paths 将 S1 至 S8 中启用的工位绑定到不同的模拟物理路径。source(binding, phase) 按时间返回一组组 Endpoint 观测，只应使用合成输入。phase 依次为 rom、app。空快照表示重枚举间隙，最多检查 32 组。允许端口改变，拓扑、只读身份和板型必须一致，应用态还要核对固件版本。同一路径多设备、同一身份多路径或同端口多端点会拦截。客户端和 ZIP 均不能配置回调。可在桌面用「拓扑变化」和「多重枚举」注入故障。

## 前后端与离线测试

桌面默认使用子进程管道。POSIX 系统可在权限 0700 的私有目录运行单客户端服务，另开终端连接。正常停止服务用 Ctrl+C。异常退出留下套接字时，确认服务已停止后再清理旧的 control.sock。

```sh
esp-batch-station --root ./practice --parallel 4 serve --socket
esp-batch-station --root ./practice ui --connect
```

`serve` 默认从标准输入读取 UTF-8 JSON Lines，每行最多 64 KiB，每条命令返回一个含 ok 和 data 或 error 的对象。以下请求需逐条发送，等待结果后再继续。断开后不重放修改请求，重新查询状态并显式开启接入。

```jsonl
{"v":1,"op":"state"}
{"v":1,"op":"arm","lot":"DEMO","operator":"qa"}
{"v":1,"op":"insert","slot":"S1","board":"DEMO","mac":"020000000001","sn":"SIM-1"}
{"v":1,"op":"pause"}
{"v":1,"op":"history","lot":"DEMO","query":"SIM-1","offset":0,"limit":100}
{"v":1,"op":"report","lot":"DEMO"}
```

- 引擎维护 S1 到 S8，支持 1 到 8 个并发任务。可插拔的工装接口仅使用内存实现。核对空片、保护状态、芯片、容量、基础包回读、目标镜像回读和运行态身份。不会改写出厂 MAC 或 eFuse。
- 可选 vision 模块对合成 JPEG 流执行真实像素解码，覆盖两种分辨率、三档帧率配置，检测静止、超限、截断和尺寸异常。传感器、EV-MUX、资源部署、Mikan 启动和 JPEG 计数均为模拟观测。帧率标签不代表实测吞吐。
- 在源码目录安装 pytest 和 jsonschema 后运行 `python -m pytest`。在隔离图形显示环境设置 `ESP_BATCH_TEST_UI=1` 启用实际 Tk 交互测试。真实工装传输、USB 拓扑与重新枚举、供电、串口读写、断电恢复、传感器和 UVC 采集仍需独立验收。

## 设计参考

- [Microchip MPLAB IPE](https://developerhelp.microchip.com/xwiki/bin/view/software-tools/ipe/production-mode/settings/) 的操作权限和次数限制用于设计后台授权及硬上限。
- [NXP MCUXpresso](https://docs.mcuxpresso.nxp.com/secure/25.06/07_generic_workflows.html) 的制造交付流程用于设计单 ZIP 交接。
- [ST 自动模式](https://dev.st.com/stm32cube-docs/prog/2.23.0/en/docs/markup/CubeProg_UserManual/Automatic_mode.html) 的连接限制用于设计歧义拦截。
- [TI MSP-GANG](https://www.ti.com/lit/ug/slau358q/slau358q.pdf) 的序列号管理用于设计本地 SN 追溯。
- [Renesas Flash Programmer](https://www.renesas.com/en/document/tnn/notification-renesas-flash-programmer-command-line-option-function-effective-programming-renesas-mcu) 的批处理方式用于设计命令接口和日志导出。
